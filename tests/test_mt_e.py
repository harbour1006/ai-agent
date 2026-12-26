"""Three owners, application wallets (never the CD test wallet), local mock only."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from urllib.parse import urldefrag
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.exc import DBAPIError

from app.core.operating import Operating
from app.db.models import (
    FundsGrant,
    LedgerEntry,
    Merchant,
    OperatingScope,
    OrderScope,
    RequestScope,
    UsageRecord,
)
from app.db.repo import Repository
from tests.conftest import _migrate, chat_body
from tests.mt_seed import SELF
from tests.test_admin_operations import headers, rows
from tests.test_checkout import options
from tests.test_console import policy, post
from tests.test_funds import PRE, prepare, reverse, submit
from tests.test_mt_b import invite
from tests.test_mt_c import approve, credentials, grant, identities, signed
from tests.test_mt_d import CHAT, MODEL, NEW, SALE, setup
from tests.test_web_auth import ORIGIN

ORDERS = "/api/console/orders"


@pytest.fixture
def database_url(request, tmp_path):
    base = request.getfixturevalue("database_url")
    if base.startswith("postgresql"):
        return base
    url = f"sqlite+aiosqlite:///{tmp_path}/gateway_test.sqlite3"
    _migrate(url)
    return url


@pytest.fixture
def ef(db, monkeypatch, tmp_path, gateway_factory, fake_upstream, request):
    a, b, password = identities(db)
    default = db.issue_key()
    grants = [grant(t) for t in (SELF, a, b)]
    for g in grants:
        assert approve(db, g, tmp_path) == 0
    monkeypatch.setenv("MT_B_TENANTS", json.dumps({str(t): [MODEL] for t in (a, b)}))

    async def old(repo, tid):
        changes = Repository(repo._sessions, management_owner=tid)
        cid = (await changes.create_customer("same")).id
        _, plain = await changes.issue_key(cid, "old", [MODEL], 5, 1)
        return cid, plain

    (a1, old_key), (a2, _), (b1, _) = [db.run(lambda r, t=t: old(r, t)) for t in (a, a, b)]
    monkeypatch.delenv("MT_B_TENANTS")
    signers = {}

    async def enroll(repo):
        async with repo._sessions.begin() as session:
            for g in grants:
                session.add(OperatingScope(tenant_id=g.tenant_id, subject=g.subject))
                await session.flush()
                merchant = uuid4().hex
                signers[g.tenant_id, merchant, 1] = SecretStr(secrets.token_hex(32))
                session.add(Merchant(tenant_id=g.tenant_id, identity=merchant, version=1))

    db.run(enroll)
    rt = Operating([SELF, a, b], signers)
    monkeypatch.setenv("MT_C_EXERCISE", "1")
    monkeypatch.setenv("MT_C_INFERENCE", json.dumps(credentials(grants)))
    scenario = getattr(request, "param", "ok")
    gw = gateway_factory(
        **options(),
        default_key=default,
        web_origin=ORIGIN,
        exercise=rt,
        model_config_source="database",
        model_fake_url=fake_upstream.url + f"/{scenario}/v1/chat/completions",
        settlement_journal_path=tmp_path / "ef-settlement.jsonl",
    )
    with ExitStack() as stack:
        x, y, root, s = [
            signed(stack, gw, password, n) for n in ("alpha", "beta", "platform", "self")
        ]
        ka = setup(x, NEW, a1)
        kb = setup(y, SALE, b1)
        u, v, w, z = [
            invite(stack, gw, c, n, str(cid))
            for c, n, cid in [
                (x, "member-a", a1),
                (x, "member-aa", a1),
                (x, "member-a2", a2),
                (y, "member-b", b1),
            ]
        ]
        yield gw, rt, x, y, root, s, u, v, w, z, a1, a2, b1, ka, kb, old_key


def order(user, amount="10", token=None):
    r = post(user, ORDERS, dict(confirmed=True, amount=amount), token)
    assert r.status_code == 200, r.status_code
    return r.json()["id"]


def pay(user, oid):
    result = post(user, f"{ORDERS}/{oid}/checkout", dict(confirmed=True))
    assert result.status_code == 200
    url, token = urldefrag(result.json()["payment_url"])
    with httpx.Client(trust_env=False) as c:
        response = c.post(url + "/pay", headers={"X-Checkout-Token": token})
        assert response.status_code == 200 and response.json()["status"] == "paid"


def test_wallets(ef, db, fake_upstream):
    gw, rt, a, b, root, s, u, v, w, z, a1, a2, b1, ka, kb, old = ef
    with gw.client(old) as c:
        assert c.get("/v1/models").status_code == 401
    with gw.client(ka) as c:
        assert c.post(CHAT, json=chat_body(MODEL)).status_code == 402
        assert c.get("/v1/balance").status_code == 403
        assert c.post("/v1/topups", json={"amount": "10"}).status_code == 403
    assert not fake_upstream.state.requests and not rows(db, RequestScope)
    token = headers()
    oid = order(u, token=token)
    assert order(v, token=token) == oid
    assert post(u, ORDERS, dict(confirmed=True, amount="9"), token).status_code == 409
    for c in (w, z):
        assert c.get(f"{ORDERS}/{oid}").status_code == 404
    for c in (s, b):
        assert c.get("/api/admin/orders/" + oid).status_code == 404
    assert root.get("/api/admin/orders").status_code == 403
    pay(v, oid)
    assert (
        db.balance(a1).balance_micro == 10000000
        and db.balance(a2).balance_micro == db.balance(b1).balance_micro == 0
    )
    for c in (w, z):
        pay(c, order(c, token=token))
    assert len(rows(db, OrderScope)) == 3
    for cid, key, charged in [(a1, ka, 711), (b1, kb, 948)]:
        with gw.client(key) as c:
            assert c.post(CHAT, json=chat_body(MODEL)).status_code == 200
        assert (
            db.balance(cid).balance_micro == 10000000 - charged
            and db.balance(cid).reserved_micro == 0
        )
    assert db.balance(a2).balance_micro == 10000000
    for c in (u, v):
        assert c.get("/api/console/balance").json()["balance"] == "9.999289"
    assert len(rows(db, UsageRecord)) == len(rows(db, RequestScope)) == 2
    original = rows(db, LedgerEntry, customer_id=a1, entry_type="charge")[0]
    assert b.post(PRE, json=reverse(original.id)).status_code == 404
    assert a.get("/api/admin/ledger").json()["total"] == 3
    assert b.get("/api/admin/ledger").json()["total"] == 2
    assert s.get("/api/admin/ledger/" + str(original.id)).status_code == 404
    data = prepare(a, reverse(original.id))
    token = headers()
    assert submit(a, data, token).status_code == 200 and submit(a, data, token).json()["replayed"]
    assert db.balance(a1).balance_micro == 10000000 and db.balance(b1).balance_micro == 9999052
    assert a.post(PRE, json=reverse(original.id)).status_code == 409
    assert not db.verify()


def test_key_capabilities_and_late_callback(ef, db):
    gw, rt, a, b, root, s, u, v, w, z, a1, a2, b1, ka, kb, _ = ef
    tid = rows(db, FundsGrant, customer_id=a1)[0].tenant_id

    def save(revision, **changes):
        return policy(
            a,
            str(a1),
            revision=revision,
            allowed_models=[MODEL],
            rpm_limit=100,
            concurrency_limit=8,
            max_keys=4,
            **changes,
        )

    assert save(1, allow_balance=True).status_code == 200
    with gw.client(ka) as c:
        assert c.get("/v1/balance").status_code == 200
        assert c.post("/v1/topups", json={"amount": "10"}).status_code == 403
        assert save(2, allow_topup=True).status_code == 200
        assert c.get("/v1/balance").status_code == 403
        token = headers()
        oid = c.post("/v1/topups", json={"amount": "10"}, headers=token).json()["order_id"]
        assert order(u, token=token) != oid
    old = rt.current(tid)
    raw, sig = gw.server.call(old.pay(UUID(oid)))
    bad = rt.current(rows(db, FundsGrant, customer_id=b1)[0].tenant_id).channel._sign(raw)

    def deliver(signature):
        return a.post(
            "/payments/mock/notify", content=raw, headers={"x-mock-signature": signature}
        ).status_code

    assert deliver(bad) == 400 and db.balance(a1).balance_micro == 0
    from tests.test_tenants import BASE
    from tests.test_tenants import post as command

    assert command(root, f"{BASE}/{tid}/disable", revision=1).status_code == 200
    with ThreadPoolExecutor(3) as pool:
        replies = [pool.submit(deliver, sig) for _ in range(2)]
        check = pool.submit(gw.server.call, old.cancel(UUID(oid)))
        assert all(f.result() == 200 for f in replies) and check.result().status == "paid"
    assert db.balance(a1).balance_micro == 10000000 and len(db.ledger(a1)) == 1
    assert db.balance(b1).balance_micro == 0 and not db.verify()


def test_direct_cross_reference(ef, db):
    _, _, a, b, _, _, u, _, _, z, cid, _, other, *_ = ef
    oid = order(u)
    pay(u, oid)

    async def bad(repo):
        from app.db.models import utcnow

        async with repo._sessions.begin() as session:
            session.add(
                LedgerEntry(
                    customer_id=other,
                    entry_type="reversal",
                    amount_micro=-10000000,
                    balance_after_micro=-10000000,
                    reverses_entry_id=original.id,
                    created_at=utcnow(),
                )
            )

    original = db.ledger(cid)[0]
    with pytest.raises(DBAPIError):
        db.run(bad)
    assert b.get("/api/admin/funds/" + str(cid)).status_code == 404
    assert a.get("/api/admin/funds/" + str(other)).status_code == 404


def test_cli_recovery_and_audit(ef, db, monkeypatch, capsys, fake_upstream):
    import asyncio

    from app.db import repo
    from scripts.gwctl import main_async

    gw, rt, a, b, root, s, u, v, w, z, cid, _, other, key, *_ = ef
    pay(u, order(u))
    pay(z, order(z))
    owner = rows(db, FundsGrant, customer_id=cid)[0].tenant_id
    monkeypatch.setenv("MT_EF_TENANT_ID", str(owner))

    def cli(*args):
        return asyncio.run(main_async(list(args), db.url))

    assert cli("balance", "verify") == 1
    assert cli("--tenant", "alpha", "balance", "verify") == 0
    assert cli("--tenant", "alpha", "balance", "show", "--customer", str(other)) == 1
    assert cli("--tenant", "beta", "balance", "verify") == 1
    assert cli("--inventory", "balance", "verify") == 1
    monkeypatch.setenv("MT_EF_INVENTORY", "1")
    assert cli("--inventory", "balance", "verify") == 0
    from datetime import datetime
    from zoneinfo import ZoneInfo

    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    capsys.readouterr()
    assert cli("--tenant", "alpha", "payments", "reconcile", "--from", day, "--to", day) == 0
    assert "orders=1 differences=0" in capsys.readouterr().out
    entry = db.ledger(cid)[0]
    data = prepare(a, reverse(entry.id))

    def fail(*args, **kwargs):
        raise RuntimeError

    with monkeypatch.context() as m:
        m.setattr(repo, "record_audit", fail)
        assert submit(a, data).status_code == 500
    assert db.balance(cid).balance_micro == 10000000

    async def offline(*args):
        raise ConnectionError

    with monkeypatch.context() as m:
        m.setattr(rt.balances, "settle", offline)
        with gw.client(key) as c:
            assert c.post(CHAT, json=chat_body(MODEL)).status_code == 200
        gw.server.call(rt.settler.aclose())
    pending, damaged = rt.settler._journal.load()
    assert not damaged and len(pending) == 1
    item = next(iter(pending.values()))
    rid = item.usage.request_id
    assert not gw.server.call(rt.balances.recovery_owner(rid, other, item.usage.key_id))
    assert db.balance(cid).reserved_micro > 0
    gw.server.call(rt.settler.recover())
    rt.settler._journal.append(item)
    gw.server.call(rt.settler.recover())
    assert db.balance(cid).balance_micro == 9999289 and db.balance(cid).reserved_micro == 0
    assert len(fake_upstream.state.requests) == 1 and len(db.ledger(cid)) == 2
    with pytest.raises(ValueError):
        gw.server.call(rt.balances.settle(rid, cid, 712, item.usage.model_dump()))
    assert not db.verify()


@pytest.mark.parametrize("ef", ["catalog_hold"], indirect=True)
def test_real_hold(ef, db, fake_upstream):
    from tests.test_admission import wait_until
    from tests.test_mt_c import act

    gw, rt, a, b, root, s, u, v, w, z, cid, _, other, key, *_ = ef
    pay(u, order(u))
    assert act(a, "capacity", 4, 1).status_code == 200
    with gw.client(key, timeout=25) as api, ThreadPoolExecutor(2) as pool:

        def call():
            return api.post(CHAT, json=chat_body(MODEL)).status_code

        try:
            first = pool.submit(call)
            wait_until(lambda: len(fake_upstream.state.requests) == 1)
            initial = db.balance(cid).reserved_micro
            assert initial > 0
            second = pool.submit(call)
            wait_until(lambda: db.balance(cid).reserved_micro == 2 * initial)
            assert act(a, "rotate", 5, 2).status_code == 200
        finally:
            fake_upstream.state.hold.release(2)
        assert first.result() == 200 and second.result() == 503
    assert db.balance(cid).balance_micro == 9999289 and db.balance(cid).reserved_micro == 0
    assert len(db.ledger(cid)) == 2 and len(fake_upstream.state.requests) == 1


def test_rotation_and_rollback(ef, db, monkeypatch):
    from sqlalchemy import update

    from app.core import payments
    from app.core.errors import GatewayError

    gw, rt, a, b, root, s, u, v, w, z, cid, _, other, *_ = ef
    owner = rows(db, FundsGrant, customer_id=cid)[0].tenant_id
    original = rt.current(owner)
    oid = UUID(order(u))
    payload = gw.server.call(original.pay(oid))

    async def rotate():
        async with rt.primary.begin() as session:
            await session.execute(
                update(Merchant).where(Merchant.tenant_id == owner).values(version=2)
            )
        new = payments.Payments(
            rt.primary,
            gw.settings.model_copy(
                update=dict(
                    mock_merchant_id=original.channel.merchant,
                    mock_payment_secret=SecretStr(secrets.token_hex(32)),
                )
            ),
            owner=owner,
            version=2,
        )
        rt.active[owner] = rt.services[owner, 2] = new

    gw.server.call(rotate())

    def fail(*args, **kwargs):
        raise RuntimeError

    with monkeypatch.context() as m:
        m.setattr(payments, "record_audit", fail)
        with pytest.raises(GatewayError):
            gw.server.call(rt.notify(*payload))
    assert not db.ledger(cid)
    gw.server.call(rt.notify(*payload))
    gw.server.call(rt.notify(*payload))
    assert db.balance(cid).balance_micro == 10000000
    new = order(v)
    assert rows(db, OrderScope, order_id=UUID(new))[0].version == 2
    pay(v, new)
    assert db.balance(cid).balance_micro == 20000000
    assert db.balance(other).balance_micro == 0


def test_admin_session_and_duplicate(ef, db):
    gw, rt, a, b, root, s, u, v, w, z, cid, _, other, *_ = ef
    pay(u, order(u))
    original = db.ledger(cid)[0]
    cmd = prepare(a, reverse(original.id))
    token = headers()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: submit(a, cmd, token), range(2)))
    assert sorted(r.json()["replayed"] for r in results) == [False, True]
    assert db.balance(cid).balance_micro == 0 and db.balance(other).balance_micro == 0
    assert len(db.ledger(cid)) == 2 and not db.verify()


def test_financial_reports_and_daily_isolation(ef, db, monkeypatch, capsys):
    import asyncio
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.core import reconciliation_run as daily
    from app.core.catalog import FLASH
    from app.db.models import ReconciliationRun
    from scripts.gwctl import main_async

    gw, rt, a, b, root, s, u, v, w, z, cid, second, other, ka, kb, _ = ef
    summary = "/api/admin/reports/operations"
    usage = "/api/admin/usage"
    snapshot = "/api/admin/upstream-balances"
    upload = "/api/admin/reconciliation/upload"
    runs = "/api/admin/reconciliation/runs"
    platform = "/api/platform/workspace"
    before = root.get(platform).json()
    for actor, amount in [(a, "100"), (b, "75")]:
        assert post(actor, snapshot, dict(amount=amount)).status_code == 200
    for member in (u, w, z):
        pay(member, order(member))
    assert a.get(summary).json()["summary"]["net_consumption"] == "0.000000"
    for key in (ka, kb):
        with gw.client(key) as c:
            assert c.post(CHAT, json=chat_body(MODEL)).status_code == 200
    now = root.get(platform).json()
    assert now["requests"] == before["requests"] + 2 and now["tokens"] == before["tokens"] + 174
    assert set(now) == {"requests", "tokens", "id", "active", "disabled", "total"}
    assert s.get(usage).json()["total"] == 0
    assert s.get(snapshot).json()["snapshots"] == []
    assert w.get("/api/console/overview").json()["balance"] == "10.000000"
    for actor, enterprise, net, profit, remaining in [
        (a, cid, "0.000711", "0.00023700", "99.99952600"),
        (b, other, "0.000948", "0.00047400", "74.99952600"),
    ]:
        data = actor.get(summary).json()
        summary_row = data["summary"]
        assert summary_row["net_consumption"] == net and summary_row["estimated_profit"] == profit
        assert summary_row["known_cost"] == "0.00047400"
        assert len(data["by_customer"]) == 1 and data["by_customer"][0]["customer_id"] == str(
            enterprise
        )
        assert actor.get("/api/admin/overview").json()["requests"] == 1
        assert actor.get(usage).json()["total"] == 1
        assert actor.get(snapshot).json()["estimate"]["remaining"] == remaining
        assert len(actor.get(snapshot).json()["snapshots"]) == 1
    record = a.get(usage).json()["items"][0]
    other_record = b.get(usage).json()["items"][0]
    assert record["upstream_request_id"] == other_record["upstream_request_id"]
    assert a.get(usage + "/" + other_record["id"]).status_code == 404
    assert b.get(usage, params={"customer_id": str(cid)}).json()["total"] == 0
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    def body(tokens):
        details = dict(
            requestId=record["upstream_request_id"],
            startTime=day + " 10:00:00",
            inferenceName=FLASH,
            statusCode=200,
            callResult=True,
            promptTokens=37,
            completionTokens=tokens,
            implicitlyCacheTokens=0,
            explicitCacheTokens=0,
            thinkTokens=0,
        )
        return dict(
            date=day,
            source_confirmed=True,
            manifest=json.dumps(
                dict(date=day, complete=True, total=1, scope="all", pages=["p.json"])
            ),
            pages={"p.json": json.dumps(dict(state="OK", body=dict(data=[details], total=1)))},
        )

    alerts = []

    async def notice(*args):
        alerts.append(args[1])

    monkeypatch.setattr(daily, "send_alert", notice)
    assert post(a, upload, body(50) | {"source_confirmed": False}).status_code == 400
    assert post(a, upload, body(50) | {"pages": {}}).status_code == 400
    one = post(a, upload, body(50))
    assert one.status_code == 200, one.text
    two = post(b, upload, body(50))
    assert two.status_code == 200, two.text
    x, y = one.json(), two.json()
    assert (
        x["run_id"] != y["run_id"]
        and x["summary"]["paired_count"] == y["summary"]["paired_count"] == 1
    )
    assert set(x["summary"]["customers"]) == {str(cid)} and set(y["summary"]["customers"]) == {
        str(other)
    }
    assert b.get(runs + "/" + x["run_id"]).status_code == 404
    assert s.get(runs).json()["total"] == 0
    previous = len(alerts)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: post(a, upload, body(51)).json(), range(2)))
    changed = results[0]
    assert changed["previous_run_id"] == x["run_id"] and changed["run_id"] == results[1]["run_id"]
    assert len(alerts) == previous + 1
    assert b.get(runs).json()["total"] == 1 and a.get(runs).json()["total"] == 2
    finding = a.get(runs + "/" + changed["run_id"]).json()["findings"][0]
    endpoint = "/api/admin/reconciliation/findings/" + finding["id"] + "/review"
    payload = dict(reason="test", conclusion="no_adjustment")
    assert post(b, endpoint, payload).status_code == 404
    assert post(a, endpoint, payload).status_code == 200
    assert post(a, upload, body(50)).json()["previous_run_id"] == changed["run_id"]
    assert len(rows(db, ReconciliationRun)) == 4
    assert str(other) not in a.get("/api/admin/audit", params={"page_size": 100}).text
    owner = rows(db, FundsGrant, customer_id=cid)[0].tenant_id
    monkeypatch.setenv("MT_EF_TENANT_ID", str(owner))
    capsys.readouterr()
    args = ["--tenant", "alpha", "report", "margin", "--from", day, "--to", day]
    assert asyncio.run(main_async(args, db.url)) == 0
    assert "estimated_margin=0.00023700" in capsys.readouterr().out
    assert (
        asyncio.run(main_async(["--tenant", "alpha", "reconcile", "show", y["run_id"]], db.url))
        != 0
    )
    assert (
        submit(
            a,
            prepare(a, reverse(rows(db, LedgerEntry, customer_id=cid, entry_type="charge")[0].id)),
        ).status_code
        == 200
    )
    final = a.get(summary).json()["summary"]
    assert final["margin_rate"] is None and final["estimated_profit"] == "-0.00047400"
    assert a.get(snapshot).json()["estimate"]["remaining"] == "99.99952600"
    assert db.balance(cid).balance_micro == 10000000 and db.balance(other).balance_micro == 9999052


def test_orphan_requires_dispatch_evidence(ef, db):
    from app.core import directory
    from app.core.keys import hash_key

    gw, rt, _, _, _, _, u, _, _, _, cid, _, _, key, *_ = ef
    pay(u, order(u))

    async def crash():
        async with rt.primary() as session:
            principal = await directory.lookup(session, hash_key(key))
            model = (await directory.routes(session, principal.tenant_id))[0]
        for rid in ("pending", "orphan"):
            assert (
                await rt.balances.hold(
                    rid, cid, 1000, snapshot=directory.hold_snapshot(principal, model)
                )
            ).ok
        async with rt.primary.begin() as session:
            await rt.dispatch(session, "pending", principal)
        assert await rt.settler.sweep(0) == 1
        assert not await rt.balances.release_hold("pending")

    gw.server.call(crash())
    assert db.balance(cid).reserved_micro == 1000 and not db.verify()


def test_finance_operator_and_missing_export(ef, db, monkeypatch, tmp_path, capsys):
    import asyncio
    from datetime import datetime

    from app.core.margin import BEIJING
    from scripts.gwctl import main_async
    from tests.test_tenants import ACTIVATE, INVITES, LOGIN, client, recipient

    gw, rt, a, b, root, s, u, v, w, z, cid, _, other, key, *_ = ef
    pay(u, order(u))
    with gw.client(key) as c:
        assert c.post(CHAT, json=chat_body(MODEL)).status_code == 200
    for role in ("operator", "finance"):
        name = "ef-" + role
        link = a.post(INVITES, json=recipient(name) | dict(role=role)).json()["link"]
        with client(gw) as member:
            password = secrets.token_urlsafe(20)
            assert (
                member.post(
                    ACTIVATE, json=dict(token=link.split("#token=")[1], password=password)
                ).status_code
                == 200
            )
            assert member.post(LOGIN, json=dict(login=name, password=password)).status_code == 200
            ledger = member.get("/api/admin/ledger").json()["items"]
            assert len(ledger) == 2 and all(r["customer_id"] == str(cid) for r in ledger)
            usage = member.get("/api/admin/usage").json()["items"][0]
            if role == "operator":
                assert all("request_id" not in r and "operator" not in r for r in ledger)
                assert "cost_amount" not in usage and "request_id" not in usage
                assert member.get("/api/admin/holds?request_id=req_unknown").status_code == 403
                assert member.get("/api/admin/audit").status_code == 403
            else:
                assert "key_id" not in usage and "cost_amount" in usage
                assert member.get("/api/admin/api-keys").status_code == 403
    owner = rows(db, FundsGrant, customer_id=cid)[0].tenant_id
    monkeypatch.setenv("MT_EF_TENANT_ID", str(owner))
    monkeypatch.setenv("MT_EF_INBOX", str(tmp_path))
    day = datetime.now(BEIJING).date().isoformat()
    cmd = ["--tenant", "alpha", "reconcile", "run", "--date", day, "--operator", "local"]
    assert asyncio.run(main_async(cmd, db.url)) == 1
    capsys.readouterr()
    assert asyncio.run(main_async([*cmd, "--confirm-source"], db.url)) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "incomplete" and result["summary"]["issues"] == {"missing_file": 1}
    assert b.get("/api/admin/reconciliation/runs").json()["total"] == 0
