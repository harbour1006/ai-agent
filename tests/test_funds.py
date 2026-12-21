"""8D web transactions against real account, payment and journal repositories."""

import secrets
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import event, update

from app.core.errors import GatewayError
from app.core.payments import Payments
from app.db.models import AuditEvent, CustomerBalance, LedgerEntry, PaymentCallback, TopupOrder
from app.db.repo import LedgerError
from tests.test_admin_operations import ACTIVATE, INVITES, headers, identity, login, race, rows
from tests.test_checkout import options
from tests.test_web_auth import ORIGIN, csrf, seed

BASE = "/api/admin/"
FUNDS = BASE + "funds"
PRE = FUNDS + "/preview"
POST = FUNDS + "/commit"
LEDGER = BASE + "ledger"
ORDERS = BASE + "orders"
CALLBACKS = BASE + "payment-callbacks"
HOLDS = BASE + "holds"


@pytest.fixture
def web(gateway_factory):
    return gateway_factory(web_origin=ORIGIN)


@pytest.fixture
def finance(web, db):
    with httpx.Client(base_url=web.url) as client:
        login(client, seed(db, "finance")[0])
        yield client


def body(cid, amount="10", action="credit"):
    return dict(action=action, customer_id=str(cid), amount=amount, reason="财务核实")


def reverse(entry):
    return dict(action="reverse", entry_id=str(entry), reason="录入错误")


def prepare(client, data):
    preview = client.post(PRE, json=data)
    assert preview.status_code == 200, preview.status_code
    return dict(**data, confirmed=True, preview_token=preview.json()["preview_token"])


def submit(client, data, token=None):
    return client.post(POST, json=data, headers=token or headers())


def test_full_flow(finance, db):
    c = finance
    cid = db.create_customer(balance_micro=0)
    data = prepare(c, body(cid))
    token = headers()
    assert not db.ledger(cid)
    r = submit(c, data, token).json()
    assert not r["replayed"]
    assert r["entry"]["balance_after"] == "10.000000"
    assert submit(c, dict(data, amount="10.0", preview_token="expired"), token).json() == dict(
        r, replayed=True
    )
    assert submit(c, dict(data, reason="其他"), token).status_code == 409
    assert submit(c, data).status_code == 409
    debit = submit(c, prepare(c, body(cid, "2.500001", "debit"))).json()["entry"]
    assert debit["balance_after"] == "7.499999"
    undo = reverse(debit["id"])
    result = submit(c, prepare(c, undo)).json()["entry"]
    assert result["amount"] == "2.500001" and result["balance_after"] == "10.000000"
    for invalid in (undo, reverse(result["id"])):
        assert c.post(PRE, json=invalid).status_code == 409
    assert c.get(LEDGER + "/" + debit["id"]).json()["reversed_by"] == result["id"]
    assert c.get(LEDGER, params={"customer_id": str(cid), "page_size": 1}).json()["total"] == 3
    assert c.get(FUNDS, params={"q": str(cid)}).json()["items"][0]["available"] == "10.000000"
    assert c.get(FUNDS + "/" + str(cid)).json()["consistent"]
    assert c.get(ORDERS).status_code == c.get(CALLBACKS).status_code == 404
    (audit,) = rows(db, AuditEvent, object_id=result["id"])
    assert audit.details["source"] == "web" and audit.details["balance_before"] == "7.499999"
    assert audit.operator == result["operator"]
    assert c.get(BASE + "api-keys").status_code == 403


def test_amount_and_binding(finance, db):
    c = finance
    cid = db.create_customer(balance_micro=0)
    for amount in [
        1,
        1.5,
        "0",
        "-1",
        "+1",
        "1.0000000",
        "NaN",
        "Infinity",
        "1e2",
        " 1",
        "1" * 500,
        "9223372036854.775808",
        None,
    ]:
        assert c.post(PRE, json=body(cid, amount)).status_code == 400
    for fields in [
        dict(reason="  "),
        dict(reason="a\nb"),
        dict(operator="other"),
        dict(reason="Bearer " + secrets.token_hex()),
    ]:
        assert c.post(PRE, json=body(cid) | fields).status_code == 400
    data = prepare(c, body(cid, "0.000001"))
    assert c.post(POST, json=data).status_code == 400
    for field in [
        dict(amount="1"),
        dict(action="debit"),
        dict(reason="篡改"),
        dict(confirmed=False),
        dict(preview_token="bad"),
    ]:
        assert submit(c, data | field).status_code == 409
    with patch(
        "app.core.funds.time.time", return_value=int(data["preview_token"].split(".")[0]) + 301
    ):
        assert submit(c, data).status_code == 409
    assert submit(c, data).json()["entry"]["balance_after"] == "0.000001"
    assert c.post(PRE, json=body(cid, "9223372036854.775807")).status_code == 400
    c.headers.pop("X-CSRF-Token")
    assert submit(c, data).status_code == 403


def test_risk_and_holds(finance, db):
    c = finance
    cid = db.create_customer(balance_micro=10000000)
    draft = body(cid, "8", "debit")
    stale = prepare(c, draft)
    assert db.balances(lambda b: b.hold("req_hold", cid, 3000000)).ok
    assert submit(c, stale).status_code == 409
    preview = c.post(PRE, json=draft).json()
    assert preview["negative"] and preview["available_after"] == "-1.000000"
    data = prepare(c, draft)
    assert submit(c, data).status_code == 409
    assert submit(c, dict(data, risk_confirmed=True)).status_code == 200
    item = c.get(HOLDS, params={"status": "held"}).json()["items"][0]
    assert item["recovery"] == "unknown" and item["amount"] == "3.000000"
    assert not db.balances(lambda b: b.hold("req_next", cid, 1)).ok
    assert db.balances(lambda b: b.release_hold("req_hold")) == 3000000
    assert db.balance(cid).available_micro == 2000000
    assert (
        submit(c, prepare(c, draft) | dict(risk_confirmed=True)).json()["entry"]["balance_after"]
        == "-6.000000"
    )


def test_rollback_and_mismatch(finance, db):
    c = finance
    cid = db.create_customer(balance_micro=0)
    data = prepare(c, body(cid))
    token = headers()

    def fail(*_):
        raise RuntimeError("audit failure")

    event.listen(AuditEvent, "before_insert", fail)
    try:
        assert submit(c, data, token).status_code == 500
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert not db.ledger(cid) and db.balance(cid).balance_micro == 0
    assert not submit(c, data, token).json()["replayed"]

    def corrupt(amount):
        async def run(repo):
            async with repo._sessions.begin() as s:
                await s.execute(
                    update(CustomerBalance)
                    .where(CustomerBalance.customer_id == cid)
                    .values(balance_micro=amount)
                )

        db.run(run)

    corrupt(12)
    try:
        assert not c.get(FUNDS + "/" + str(cid)).json()["consistent"]
        assert c.post(PRE, json=body(cid)).status_code == 409
    finally:
        corrupt(10000000)


@pytest.mark.parametrize("role", ["operator", "customer"])
def test_read_only_roles(gateway_factory, db, role):
    g = gateway_factory(web_origin=ORIGIN, **options())
    cid = g.key.customer_id
    with httpx.Client(base_url=g.url) as c:
        assert c.get(FUNDS).status_code == 401
        login(c, seed(db, role)[0])
        for path in (FUNDS, FUNDS + "/" + str(cid), LEDGER, HOLDS, ORDERS):
            r = c.get(path)
            assert r.status_code == (403 if role == "customer" else 200)
            assert all(k not in r.text for k in ("reason", "operator", "transaction_id", "key_id"))
        assert c.get(CALLBACKS).status_code == 403
        assert c.post(PRE, json=body(cid)).status_code == 403
        assert submit(c, body(cid) | dict(confirmed=True, preview_token="x")).status_code == 403


def test_order_lookup_and_reversal(gateway_factory, db):
    g = gateway_factory(web_origin=ORIGIN, **options())
    cid = db.create_customer(balance_micro=0)

    async def pay(repo):
        p = Payments(repo._sessions, g.settings)
        order = await p.create(cid, None, "1.23")
        raw, sig = await p.pay(order.id)
        with pytest.raises(GatewayError):
            await p.notify(raw, "invalid")
        for _ in range(2):
            await p.notify(raw, sig)
        return order.id, raw, sig

    oid, raw, sig = db.run(pay)
    with httpx.Client(base_url=g.url) as c:
        login(c, seed(db, "super_admin")[0])
        path = ORDERS + "/" + str(oid)
        order = c.get(path).json()
        assert order["status"] == "paid" and order["consistent"]
        assert c.get(ORDERS).json()["items"] == [order]
        assert c.get(CALLBACKS, params={"unlinked": True}).json()["total"] == 1
        linked = c.get(CALLBACKS, params={"order_id": str(oid)})
        assert {r["result"] for r in linked.json()["items"]} == {"credited", "duplicate"}
        assert not any(v in linked.text for v in ("fields", "digest", sig, "merchant"))
        assert len(rows(db, PaymentCallback)) == 3
        data = reverse(order["entry_id"])
        assert c.post(PRE, json=data | {"amount": "2"}).status_code == 400
        result = submit(c, prepare(c, data)).json()["entry"]
        db.run(lambda repo: Payments(repo._sessions, g.settings).notify(raw, sig))
        assert c.get(path).json() == order | {"reversed_by": result["id"]}
        assert db.balance(cid).balance_micro == 0 and len(db.ledger(cid)) == 2
        assert rows(db, TopupOrder)[0].status == "paid"


def test_dates(finance, db):
    cid = db.create_customer(balance_micro=0)

    async def data(repo):
        async with repo._sessions.begin() as session:
            for i in (15, 16):
                session.add(
                    LedgerEntry(
                        customer_id=cid,
                        entry_type="credit",
                        amount_micro=1,
                        balance_after_micro=i - 14,
                        created_at=datetime(2025, 1, 1, i, tzinfo=UTC),
                    )
                )
            await session.execute(
                update(CustomerBalance)
                .where(CustomerBalance.customer_id == cid)
                .values(balance_micro=2)
            )

    db.run(data)
    for day in ["2025-01-01", "2025-01-02"]:
        result = finance.get(
            LEDGER, params={"customer_id": str(cid), "date_from": day, "date_to": day}
        ).json()
        assert result["total"] == 1 and result["items"][0]["source"] == "unknown"
    assert (
        finance.get(LEDGER, params={"date_from": "2025-01-01", "date_to": "2025-05-02"}).status_code
        == 400
    )


def test_concurrent(web, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("requires PostgreSQL row locks")
    cid = db.create_customer(balance_micro=0)
    with httpx.Client(base_url=web.url) as a, httpx.Client(base_url=web.url) as b:
        credentials = seed(db, "super_admin")[0]
        login(a, credentials)
        login(b, credentials)
        token = headers()
        cmd = prepare(a, body(cid))
        results = race(lambda: submit(a, cmd, token), lambda: submit(b, cmd, token))
        assert sorted(r.json()["replayed"] for r in results) == [False, True]
        entry = results[0].json()["entry"]["id"]
        token = headers()
        first = prepare(a, body(cid, "1"))
        second = prepare(b, body(cid, "2"))
        assert sorted(
            r.status_code
            for r in race(lambda: submit(a, first, token), lambda: submit(b, second, token))
        ) == [200, 409]
        with httpx.Client(base_url=web.url) as f:
            invite = (
                a.post(INVITES, json=identity("second", "finance"))
                .json()["link"]
                .split("#token=")[1]
            )
            password = secrets.token_urlsafe(24)
            csrf(f)
            assert f.post(ACTIVATE, json={"token": invite, "password": password}).status_code == 200
            login(f, {"login": "second", "password": password})
            x = prepare(a, reverse(entry))
            y = prepare(f, reverse(entry))
            assert submit(f, x).status_code == 409
            assert sorted(
                r.status_code for r in race(lambda: submit(a, x), lambda: submit(f, y))
            ) == [200, 409]
        target = db.ledger(cid)[1].id
        undo = prepare(a, reverse(target))

        def cli():
            try:
                db.balances(lambda r: r.reverse(target, "test", "cli"))
                return 200
            except LedgerError:
                return 409

        assert sorted(race(lambda: submit(a, undo).status_code, cli)) == [200, 409]
        assert db.balance(cid).balance_micro == 0


def test_payment_hold_and_settle_compete(gateway_factory, db):
    from tests.test_billing import _usage_values

    if not db.url.startswith("postgresql"):
        pytest.skip("requires PostgreSQL row locks")
    g = gateway_factory(web_origin=ORIGIN, **options())
    cid = g.key.customer_id
    with httpx.Client(base_url=g.url) as c:
        login(c, seed(db, "finance")[0])
        expected = db.balance(cid).balance_micro

        def concurrent(task):
            nonlocal expected
            data = prepare(c, body(cid, "1"))
            result, other = race(lambda: submit(c, data), task)
            assert result.status_code in (200, 409)
            if result.status_code == 200:
                expected += 1000000
            return other

        assert concurrent(lambda: db.balances(lambda b: b.hold("req_race", cid, 500))).ok
        assert db.balance(cid).reserved_micro == 500
        values = _usage_values("req_race", cid, g.key.key_id)
        concurrent(lambda: db.balances(lambda b: b.settle("req_race", cid, 474, values)))
        expected -= 474
        assert db.balance(cid).reserved_micro == 0

        async def payment(repo):
            p = Payments(repo._sessions, g.settings)
            o = await p.create(cid, None, "2")
            return await p.pay(o.id)

        payload = db.run(payment)
        concurrent(
            lambda: db.run(lambda repo: Payments(repo._sessions, g.settings).notify(*payload))
        )
        expected += 2000000
        assert db.balance(cid).balance_micro == expected and not db.verify()


def test_pending_read_only(db, tmp_path, gateway_factory):
    from app.core.journal import SettlementJournal
    from app.db.repo import BalanceRepository
    from tests.test_journal import _pending

    path = tmp_path / "journal"
    item = _pending(db)
    SettlementJournal(path).append(item)
    with path.open("ab") as f:
        f.write(b"invalid\n")
    with patch.object(BalanceRepository, "settle", side_effect=ConnectionError) as failure:
        g = gateway_factory(
            web_origin=ORIGIN, settlement_journal_path=path, settlement_retry_window_seconds=0
        )
        with httpx.Client(base_url=g.url) as c:
            login(c, seed(db, "finance")[0])
            before = path.read_bytes()
            for _ in range(2):
                r = c.get(HOLDS, params={"request_id": item.usage.request_id})
                assert r.json()["items"][0]["recovery"] == "pending" and str(path) not in r.text
            assert db.balance(item.usage.customer_id).reserved_micro == 500
            assert path.read_bytes() == before
            failure.assert_awaited_once()
    g.server.call(g.proxy.settler.recover())
    assert not db.balance(item.usage.customer_id).reserved_micro


def test_disabled_and_hidden_orders(finance, db):
    cid = db.create_customer(balance_micro=0)
    cmd = prepare(finance, body(cid))
    db.run(lambda repo: repo.set_customer_status(cid, False))
    assert submit(finance, cmd).status_code == 409
    assert submit(finance, prepare(finance, body(cid))).status_code == 200
    assert finance.get(FUNDS + "/" + str(cid)).json()["status"] == "disabled"
    assert finance.get(ORDERS).status_code == 404
    assert finance.get(CALLBACKS).status_code == 404


def test_read_order_states(gateway_factory, db):
    from app.db.models import MockPaymentTransaction, utcnow

    g = gateway_factory(web_origin=ORIGIN, **options())
    cid = g.key.customer_id

    async def create(repo):
        p = Payments(repo._sessions, g.settings)
        one = await p.create(cid, None, "1")
        two = await p.create(cid, None, "2")
        await p.cancel(two.id)
        return one.id, two.id

    one, two = db.run(create)

    async def late(repo):
        p = Payments(repo._sessions, g.settings)
        async with repo._sessions.begin() as s:
            tx = await s.get(MockPaymentTransaction, two)
            tx.status = "paid"
            tx.paid_at = utcnow()
            payload = p.channel.notification(tx)
        await p.notify(*payload)

    with httpx.Client(base_url=g.url) as c:
        login(c, seed(db, "finance")[0])
        before = db.balance(cid)
        assert c.get(ORDERS + "/" + str(one)).json()["status"] == "pending"
        path = ORDERS + "/" + str(two)
        closed = c.get(path).json()
        assert closed["status"] == "closed"
        assert before == db.balance(cid)
        db.run(late)
        paid = c.get(path).json()
        assert (
            paid["status"] == "paid"
            and paid["closed_at"] == closed["closed_at"]
            and paid["consistent"]
        )
        assert db.balance(cid).balance_micro == before.balance_micro + 2000000
