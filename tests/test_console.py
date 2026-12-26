"""8F: independent web identities, shared customer grants and real loopback requests."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from urllib.parse import urldefrag
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from sqlalchemy import event

from app.core.passwords import hash_password
from app.core.ratelimit import SlidingWindowRateLimiter
from app.db.models import AuditEvent, CustomerPolicy, TopupOrder, User
from app.db.repo import ManagementConflict
from tests.conftest import chat_body
from tests.mt_seed import SELF
from tests.test_admin_operations import CHAT, headers, login, race, rows, wait_until
from tests.test_checkout import options
from tests.test_gate import FakeClock
from tests.test_migrations import _config
from tests.test_web_auth import ORIGIN

ROOT = "/api/console/"
KEYS = ROOT + "api-keys"
ORDERS = ROOT + "orders"
MODEL = "deepseek-v4.1-flash"
POLICY = dict(
    revision=0,
    rpm_limit=6,
    concurrency_limit=2,
    max_keys=2,
    allowed_models=[MODEL],
    self_service=True,
    confirmed=True,
    reason="测试授权",
)
ISSUE = dict(name="项目", allowed_models=[MODEL])


def path(cid):
    return f"/api/admin/customers/{cid}/access-policy"


def post(client, url, data, token=None):
    return client.post(url, json=data, headers=token or headers())


def policy(admin, cid, **changes):
    return post(admin, path(cid), POLICY | changes)


def issue(c, **changes):
    response = post(c, KEYS, ISSUE | changes)
    assert response.status_code == 200
    return response.json()


@pytest.fixture
def workspace(db, gateway_factory):
    clock = FakeClock()
    with ExitStack() as stack:

        def start(mock=False, **kwargs):
            gw = gateway_factory(
                web_origin=ORIGIN,
                rate_limiter=SlidingWindowRateLimiter(60, clock),
                **(options() if mock else {}),
                **kwargs,
            )

            def user(role="customer", cid=None):
                name = "u" + uuid4().hex[:12]
                password = secrets.token_urlsafe(24)
                if role == "customer" and not cid:
                    cid = db.create_customer(balance_micro=0)

                async def create(repo):
                    async with repo._sessions.begin() as s:
                        s.add(
                            User(
                                tenant_id=SELF,
                                username=name,
                                username_normalized=name,
                                email=name + "@example.org",
                                email_normalized=name + "@example.org",
                                display_name=name,
                                password_hash=await hash_password(password),
                                role=role,
                                status="active",
                                customer_id=cid,
                            )
                        )

                db.run(create)
                c = stack.enter_context(httpx.Client(base_url=gw.url, trust_env=False))
                login(c, {"login": name, "password": password})
                return c, cid

            return gw, user, user("super_admin")[0], clock

        yield start


def test_tenant_isolation_and_self_service(workspace, db):
    gw, user, admin, _ = workspace(mock=True, console_api_base_url="https://gateway.example.org/v1")
    a, cid = user()
    second, _ = user(cid=cid)
    b, other = user()
    assert a.get(ROOT + "guide").json()["base_url"] == "https://gateway.example.org/v1"
    assert a.get(ROOT + "balance").json()["balance"] == "0.000000"
    assert a.get(ROOT + "models").json()["items"] == []
    assert post(a, KEYS, ISSUE).status_code == 403
    assert admin.get(ROOT + "overview").status_code == 403
    assert a.get(path(cid)).status_code == 403
    assert a.get(ROOT + "overview", params={"customer_id": str(other)}).status_code == 400
    assert a.get(KEYS, params={"customer_id": str(other)}).status_code == 400
    assert policy(admin, cid).status_code == 200
    assert policy(admin, cid).status_code == 409
    assert policy(admin, other).status_code == 200
    assert a.get(ROOT + "models").json()["items"][0]["grantable"]
    for bad in [
        dict(allowed_models=["*"]),
        dict(allowed_models=["fake-ok"]),
        dict(customer_id=str(other)),
        dict(rpm_limit=999),
    ]:
        assert post(a, KEYS, ISSUE | bad).status_code in (400, 403)
    token = headers()
    k = post(a, KEYS, ISSUE, token).json()
    kid = k["id"]
    assert post(a, KEYS, ISSUE, token).json() == dict(id=kid, plaintext=None, replayed=True)
    assert post(a, KEYS, ISSUE | {"name": "other"}, token).status_code == 409
    assert second.get(KEYS).json()["total"] == 1 and b.get(KEYS).json()["total"] == 0
    assert a.get(KEYS).json()["items"][0]["rpm_limit"] == 6
    assert a.get(ROOT + "models").json()["items"][0]["callable"]
    assert k["plaintext"] not in second.get(KEYS).text and k["plaintext"] not in db.dump_text()
    assert b.get(KEYS + "/" + kid).status_code == 404
    assert b.get(ROOT + "models", params={"key_id": kid}).status_code == 404
    assert post(b, KEYS + "/" + kid + "/revoke", {"confirmed": True}).status_code == 404
    assert a.post(KEYS, json=ISSUE).status_code == 400
    for amount in ["0.99", "50000.01", "1.001", 10, "-1", "NaN"]:
        assert post(a, ORDERS, dict(amount=amount, confirmed=True)).status_code == 400
    data = dict(amount="10", confirmed=True)
    token = headers()
    order = post(a, ORDERS, data, token).json()["id"]
    assert post(second, ORDERS, data, token).json() == dict(id=order, replayed=True)
    assert post(a, ORDERS, dict(data, amount="11"), token).status_code == 409
    assert post(b, ORDERS, data, token).json()["id"] != order
    detail = ORDERS + "/" + order
    assert b.get(detail).status_code == 404
    assert post(b, detail + "/checkout", {"confirmed": True}).status_code == 404
    assert "payment_url" not in a.get(ORDERS).text
    url, secret = urldefrag(
        post(second, detail + "/checkout", {"confirmed": True}).json()["payment_url"]
    )
    for _ in range(2):
        assert (
            httpx.post(
                url + "/pay", headers={"X-Checkout-Token": secret}, trust_env=False
            ).status_code
            == 200
        )
    assert post(a, detail + "/checkout", {"confirmed": True}).status_code == 409
    assert a.get(detail).json()["status"] == "paid"
    assert db.balance(cid).balance_micro == 10000000 and not db.balance(other).balance_micro
    with gw.client(k["plaintext"]) as api:
        assert api.get("/v1/models").json()["data"][0]["id"] == MODEL
        assert api.post(CHAT, json=chat_body()).status_code == 200
        assert api.post(CHAT, json=chat_body("fake-ok")).status_code == 403
        assert api.get(ROOT + "usage").status_code == 401
        assert (
            api.post("/v1/topups", json={"amount": "10"}, headers=token).json()["order_id"] != order
        )
    assert a.get(ROOT + "overview").json()["balance"] == "9.999526"
    assert second.get(ROOT + "overview").json()["today"] == dict(
        requests=1, net_consumption="0.000474"
    )
    usage = second.get(ROOT + "usage").json()
    assert usage["total"] == usage["completed"] == 1
    u = usage["items"][0]
    assert u["charged"] == "0.000474" and u["amount"] == "0.00047400"
    entry = a.get(ROOT + "ledger", params={"entry_type": "charge"}).json()["items"][0]
    for part, oid in [("ledger", entry["id"]), ("usage", u["id"])]:
        assert b.get(ROOT + part + "/" + oid).status_code == 404
        assert second.get(ROOT + part + "/" + oid).status_code == 200
    for part in ["ledger", "usage", "holds"]:
        assert b.get(ROOT + part, params={"request_id": u["request_id"]}).json()["total"] == 0
    for part in [
        "overview",
        "usage",
        "ledger",
        "holds",
        "api-keys",
        "models",
        "orders",
        "orders/" + order,
    ]:
        response = a.get(ROOT + part)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert not any(
            x in response.text
            for x in [
                "upstream_request_id",
                "upstream_model",
                "cost_amount",
                "price_input",
                "customer_policy",
                "operator",
                'reason"',
                "recovery",
                "transaction_id",
                "key_hash",
                secret,
                k["plaintext"],
            ]
        )
    db.balances(lambda repo: repo.reverse(UUID(entry["id"]), "private", "ops"))
    assert a.get(ROOT + "usage/" + u["id"]).json()["settlement"] == "reversed"
    assert a.get(ROOT + "overview").json()["today"]["net_consumption"] == "0.000000"
    assert post(second, KEYS + "/" + kid + "/revoke", {"confirmed": True}).status_code == 200
    with gw.client(k["plaintext"]) as api:
        assert api.post(CHAT, json=chat_body()).status_code == 401
    assert second.get(ROOT + "usage").json()["total"] == 1
    db.run(lambda repo: repo.set_customer_status(cid, False))
    assert a.get(ROOT + "balance").status_code == 401
    db.run(lambda repo: repo.set_customer_status(cid, True))
    assert second.get(KEYS).status_code == 401


def test_policy_legacy_conflicts_and_rbac(workspace, db):
    gw, user, admin, _ = workspace()
    c, cid = user()
    op, _ = user("operator")
    fin, _ = user("finance")
    assert c.get(ROOT + "guide").json()["base_url"] is None
    assert (
        c.get(ORDERS).status_code == 404
        and post(c, ORDERS, dict(amount="1", confirmed=True)).status_code == 404
    )
    assert op.get(path(cid)).status_code == 200 and policy(op, cid).status_code == 403
    assert fin.get(path(cid)).status_code == 403 and policy(fin, cid).status_code == 403
    for client in (admin, op, fin):
        for page in [
            "overview",
            "models",
            "usage",
            "api-keys",
            "balance",
            "ledger",
            "holds",
            "orders",
            "guide",
        ]:
            assert client.get(ROOT + page).status_code == 403
    legacy = db.issue_key(cid, rpm=6, concurrency=2)
    assert len(c.get(ROOT + "models").json()["items"]) > 1
    assert policy(admin, cid).status_code == 409
    assert policy(admin, cid, allowed_models=["*"]).status_code == 409
    assert not rows(db, CustomerPolicy)
    db.run(lambda r: r.update_key(legacy.key_id, allowed_models=[MODEL]))
    assert policy(admin, cid).status_code == 200
    assert policy(admin, cid, revision=1, concurrency_limit=1).status_code == 409
    assert policy(admin, cid, revision=1, allowed_models=["fake-ok"]).status_code == 409
    with pytest.raises(ManagementConflict):
        db.run(lambda r: r.update_key(legacy.key_id, rpm_limit=7))
    with pytest.raises(ManagementConflict):
        db.issue_key(cid, ["*"], rpm=1, concurrency=1)
    assert policy(admin, cid, revision=1, self_service=False).status_code == 200
    assert post(c, KEYS, ISSUE).status_code == 403
    assert (
        post(c, KEYS + "/" + str(legacy.key_id) + "/revoke", {"confirmed": True}).status_code == 403
    )
    assert c.get(ROOT + "overview").json()["rpm_limit"] == 6
    assert c.get(KEYS).json()["total"] == 1
    c.headers.pop("X-CSRF-Token")
    assert post(c, KEYS, ISSUE).status_code == 403


def test_shared_window_and_rotation(workspace, db):
    gw, user, admin, clock = workspace()
    a, cid = user()
    db.credit(cid, 10000000)
    legacy = db.issue_key(cid, [MODEL], rpm=6, concurrency=2)

    def call(secret):
        with gw.client(secret) as api:
            return api.post(CHAT, json=chat_body())

    assert call(legacy.plaintext).status_code == 200
    assert policy(admin, cid).status_code == 200
    key = issue(a)
    for i in range(5):
        assert call(key["plaintext"] if i % 2 == 0 else legacy.plaintext).status_code == 200
    assert post(a, KEYS, ISSUE).status_code == 409
    assert call(key["plaintext"]).json()["error"]["code"] == "customer_rate_limit_exceeded"
    assert post(a, KEYS + "/" + key["id"] + "/revoke", {"confirmed": True}).status_code == 200
    new = issue(a)
    assert call(new["plaintext"]).status_code == 429
    assert call(gw.gateway_key).status_code == 200
    clock.now += 60
    assert call(new["plaintext"]).status_code == 200
    assert db.balance(cid).balance_micro == 10000000 - 7 * 474


def test_shared_concurrency_and_cleanup(workspace, db, fake_upstream):
    gw, user, admin, _ = workspace(gate_default_concurrency=1, queue_timeout_seconds=10)
    a, cid = user()
    model = "fake-hold_stream"
    assert policy(admin, cid, allowed_models=[model], rpm_limit=100).status_code == 200
    keys = [issue(a, allowed_models=[model]) for _ in range(2)]

    def call(i):
        with gw.client(keys[i]["plaintext"], timeout=25) as api:
            return api.post(CHAT, json=chat_body(model, stream=True))

    assert call(0).status_code == 402
    assert gw.proxy.key_limiter.in_flight(("customer", cid)) == 0
    db.credit(cid, 10000000)
    with ThreadPoolExecutor(2) as pool:
        try:
            one = pool.submit(call, 0)
            wait_until(lambda: gw.gate_stats(model).in_use == 1)
            two = pool.submit(call, 1)
            wait_until(lambda: gw.gate_stats(model).waiting == 1)
            reserved = db.balance(cid).reserved_micro
            assert call(0).json()["error"]["code"] == "customer_concurrency_limit_exceeded"
            assert db.balance(cid).reserved_micro == reserved
            assert (
                post(a, KEYS + "/" + keys[1]["id"] + "/revoke", {"confirmed": True}).status_code
                == 200
            )
        finally:
            fake_upstream.state.hold.release(2)
        assert one.result().status_code == 200 and two.result().status_code == 401
    wait_until(lambda: gw.proxy.key_limiter.in_flight(("customer", cid)) == 0)
    assert not db.balance(cid).reserved_micro and len(fake_upstream.state.requests) == 1


def test_audit_and_policy_rollback(workspace, db):
    _, user, admin, _ = workspace(mock=True)
    c, cid = user()

    def fail(*_):
        raise RuntimeError("audit unavailable")

    event.listen(AuditEvent, "before_insert", fail)
    try:
        assert policy(admin, cid).status_code == 503
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert not rows(db, CustomerPolicy)
    assert policy(admin, cid).status_code == 200
    event.listen(AuditEvent, "before_insert", fail)
    try:
        assert post(c, KEYS, ISSUE).status_code == 503
        assert post(c, ORDERS, dict(amount="1", confirmed=True)).status_code == 503
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert not rows(db, TopupOrder) and not c.get(KEYS).json()["total"]


@pytest.mark.empty_scope
def test_policy_upgrade(db):
    from tests.mt_seed import self_mapping

    config = _config(db.url)
    config.attributes["verify_mt_copy"] = self_mapping
    config.attributes["verify_mt_b"] = self_mapping
    config.attributes["verify_mt_cd"] = self_mapping
    config.attributes["verify_mt_ef"] = self_mapping
    command.downgrade(config, "0008")
    try:
        issued = db.legacy_key()
        before = db.balance(issued.customer_id)
        ledger = [r.id for r in db.ledger(issued.customer_id)]
    finally:
        command.upgrade(config, "head")
    assert (
        db.balance(issued.customer_id) == before
        and [r.id for r in db.ledger(issued.customer_id)] == ledger
    )
    assert not rows(db, CustomerPolicy)

    async def add(repo):
        async with repo._sessions.begin() as session:
            session.add(
                CustomerPolicy(
                    tenant_id=SELF,
                    customer_id=issued.customer_id,
                    allowed_models=[MODEL],
                    rpm_limit=1,
                    concurrency_limit=1,
                    max_keys=1,
                    self_service=False,
                    revision=1,
                )
            )

    db.run(add)
    with pytest.raises(RuntimeError, match="cannot discard"):
        command.downgrade(config, "0008")


def test_last_slot_race(workspace, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL policy lock race")
    _, user, admin, _ = workspace()
    a, cid = user()
    b, _ = user(cid=cid)
    assert policy(admin, cid, max_keys=1).status_code == 200

    def cli():
        try:
            db.issue_key(cid, [MODEL], rpm=6, concurrency=2)
            return 200
        except ManagementConflict:
            return 409

    def console():
        return post(a, KEYS, ISSUE).status_code

    def manager():
        return post(
            admin,
            "/api/admin/api-keys",
            dict(ISSUE, customer_id=str(cid), rpm_limit=6, concurrency_limit=2),
        ).status_code

    for other in [cli, manager, lambda: post(b, KEYS, ISSUE).status_code]:
        assert sorted(race(console, other)) == [200, 409]
        items = b.get(KEYS, params={"status": "active"}).json()["items"]
        assert len(items) == 1
        assert (
            post(b, KEYS + "/" + items[0]["id"] + "/revoke", {"confirmed": True}).status_code == 200
        )
    token = headers()
    answers = race(lambda: post(a, KEYS, ISSUE, token), lambda: post(a, KEYS, ISSUE, token))
    assert sorted(bool(r.json()["plaintext"]) for r in answers) == [False, True]
    assert b.get(ROOT + "overview").json()["remaining_keys"] == 0


def test_atomic_rate_decisions():
    clock = FakeClock()
    limiter = SlidingWindowRateLimiter(60, clock)
    assert limiter.admit("a", 1, "owner", 2).allowed
    assert not limiter.admit("a", 1, "owner", 2).allowed
    assert limiter.admit("b", 1, "owner", 2).allowed
    assert limiter.admit("c", 1, "owner", 2).customer
    assert limiter.admit("c", 1, "owner", 3).allowed
    clock.now += 60
    assert limiter.admit("c", 1, "owner", 1).allowed


def test_usage_amount_and_order_limits(workspace, db):
    from decimal import Decimal

    from tests.test_billing import _usage_values

    gw, user, admin, _ = workspace(mock=True)
    a, cid = user()
    key = db.issue_key(cid, [MODEL], rpm=2, concurrency=1)
    db.credit(cid, 1000000)
    values = _usage_values("req_round", cid, key.key_id)
    values.update(amount=Decimal("0.00038768"), usage_source="estimated", needs_reconcile=True)
    assert db.balances(lambda b: b.hold("req_round", cid, 500)).ok
    db.balances(lambda b: b.settle("req_round", cid, 388, values))
    item = a.get(ROOT + "usage").json()["items"][0]
    assert item["charged"] == "0.000388" and item["amount"] == "0.00038768"
    assert item["usage_source"] == "estimated" and item["needs_reconcile"]
    db.run(lambda repo: repo.insert_usage_record(_usage_values("req_legacy", cid, key.key_id)))
    legacy = a.get(ROOT + "usage", params={"request_id": "req_legacy"}).json()["items"][0]
    assert legacy["charged"] is None and legacy["settlement"] == "unknown"
    for amount in ("1", "50000"):
        oid = post(a, ORDERS, {"amount": amount, "confirmed": True}).json()["id"]
        gw.server.call(gw.server.app.state.payments.cancel(UUID(oid)))
        assert post(a, ORDERS + "/" + oid + "/checkout", {"confirmed": True}).status_code == 409
    assert a.get(ORDERS, params={"status": "closed"}).json()["total"] == 2
    assert a.get(ROOT + "balance").json()["balance"] == "0.999612"
    assert policy(admin, cid).status_code == 200
    db.balances(lambda b: b.adjust(cid, -2000000, "private", "ops"))
    assert a.get(ROOT + "balance").json()["available"] == "-1.000388"


def test_tighten_concurrency_in_flight(workspace, db, fake_upstream):
    gw, user, admin, _ = workspace(gate_default_concurrency=4)
    _, cid = user()
    model = "fake-hold_stream"
    db.credit(cid, 10000000)
    keys = [db.issue_key(cid, [model], rpm=10, concurrency=1) for _ in range(3)]

    def call(i):
        with gw.client(keys[i].plaintext, timeout=25) as c:
            return c.post(CHAT, json=chat_body(model, stream=True))

    with ThreadPoolExecutor(2) as pool:
        try:
            futures = [pool.submit(call, i) for i in (0, 1)]
            wait_until(lambda: len(fake_upstream.state.requests) == 2)
            assert (
                policy(
                    admin,
                    cid,
                    allowed_models=[model],
                    rpm_limit=10,
                    max_keys=3,
                    concurrency_limit=1,
                ).status_code
                == 200
            )
            assert call(2).json()["error"]["code"] == "customer_concurrency_limit_exceeded"
            fake_upstream.state.hold.release()
            wait_until(lambda: gw.gate_stats(model).in_use == 1)
            assert call(2).status_code == 429
        finally:
            fake_upstream.state.hold.release(3)
        assert all(f.result().status_code == 200 for f in futures)
        wait_until(lambda: gw.gate_stats(model).in_use == 0)
        assert call(2).status_code == 200


def test_policy_failure_and_non_writable_key(workspace, db, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    gw, user, admin, _ = workspace()
    a, cid = user()
    token = headers()
    assert post(admin, path(cid), POLICY, token).json()["replayed"] is False
    assert post(admin, path(cid), POLICY, token).json()["replayed"] is True
    assert post(admin, path(cid), POLICY | {"max_keys": 3}, token).status_code == 409
    k = issue(a)
    assert policy(admin, cid, revision=1, self_service=False).status_code == 200
    db.credit(cid, 1000000)
    with gw.client(k["plaintext"]) as api:
        assert api.post(CHAT, json=chat_body()).status_code == 200

        async def fail(_):
            raise SQLAlchemyError()

        monkeypatch.setattr(gw.proxy.repo, "find_principal", fail)
        assert api.post(CHAT, json=chat_body()).status_code == 503
        assert api.get("/v1/models").status_code == 503
    assert len(db.records()) == 1 and not db.balance(cid).reserved_micro
