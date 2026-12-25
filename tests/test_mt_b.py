"""MT-B rehearsal: exercise real cookies, dual-proof onboarding, CLI and database guards."""

import asyncio
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from uuid import UUID

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.core import audit
from app.db.models import (
    AdminIdempotencyRecord,
    ApiKey,
    AuditEvent,
    BalanceHold,
    Customer,
    CustomerBalance,
    CustomerPolicy,
    LedgerEntry,
    User,
)
from scripts.gwctl import main_async
from tests.conftest import chat_body
from tests.test_admin_operations import (
    CUSTOMERS,
    KEYS,
    OPTIONS,
    OVERVIEW,
    headers,
    new_customer,
    payload,
    rows,
)
from tests.test_console import KEYS as OWN
from tests.test_console import path, policy, post
from tests.test_tenants import (
    ACTIVATE,
    INVITES,
    LOGIN,
    client,
    create,
    deliver,
    issue,
    recipient,
)
from tests.test_web_auth import seed

pytest_plugins = ["tests.test_tenants"]

MODEL = "exercise-a-model"


def invite(stack, gw, admin, name, cid=None, role="customer"):
    member = stack.enter_context(client(gw))
    response = admin.post(INVITES, json=dict(**recipient(name), role=role, customer_id=cid))
    assert response.status_code == 200
    token = response.json()["link"].split("#token=")[1]
    password = secrets.token_urlsafe(24)
    assert member.post(ACTIVATE, json=dict(token=token, password=password)).status_code == 200
    assert member.post(LOGIN, json=dict(login=name, password=password)).status_code == 200
    return member


@pytest.fixture
def mixed(platform, db, monkeypatch, capsys):
    gw, root = platform
    with ExitStack() as stack:
        legacy = stack.enter_context(client(gw))
        assert legacy.post(LOGIN, json=seed(db, "super_admin")[0]).status_code == 200
        before = legacy.get(OVERVIEW).json()
        clients = []
        grants = {}
        for name in ("aaa", "bbb"):
            target = create(root, name)
            tid = target.split("/")[-1]
            token = issue(root, target, name)
            code = deliver(db, monkeypatch, capsys, name)
            admin = stack.enter_context(client(gw))
            password = secrets.token_urlsafe(20)
            assert (
                admin.post(
                    ACTIVATE, json=dict(token=token, password=password, activation_code=code)
                ).status_code
                == 200
            )
            assert admin.post(LOGIN, json=dict(login=name, password=password)).status_code == 200
            assert admin.get(CUSTOMERS).status_code == 403
            grants[tid] = [MODEL if name == "aaa" else "exercise-b-model"]
            clients.append(admin)
        monkeypatch.setenv("MT_B_TENANTS", json.dumps(grants))
        a, b = clients
        a1, b1 = [new_customer(c, "同名企业") for c in clients]
        a2 = new_customer(a, "同租户第二家")
        assert policy(a, a1, allowed_models=[MODEL]).status_code == 200
        yield stack, gw, root, legacy, a, b, a1, a2, b1, before


def command(db, *args):
    return asyncio.run(main_async(list(args), db.url))


def test_scope_and_keys(mixed, db, fake_upstream, capsys, monkeypatch):
    stack, gw, root, s, a, b, a1, a2, b1, before = mixed
    assert root.get(CUSTOMERS).status_code == 403
    assert a.get(CUSTOMERS, params={"tenant_id": b1}).status_code == 400
    assert (
        a.get(CUSTOMERS, headers={"X-Tenant-ID": b1}, params={"page_size": 1}).json()["total"] == 2
    )
    for actor, cid, other in [(a, a1, b1), (b, b1, a1)]:
        result = actor.get(CUSTOMERS, params={"q": "同名"}).json()
        assert result["total"] == 1 and result["items"][0]["id"] == cid
        assert set(result["items"][0]) == {"id", "status", "name", "created_at"}
        assert actor.get(CUSTOMERS + "/" + other).status_code == 404
        assert actor.get(path(other)).status_code == 404
        assert actor.post(CUSTOMERS + "/" + other + "/disable", json={}).status_code == 404
        assert post(actor, KEYS, payload(other)).status_code == 404
        for suffix in (
            "funds",
            "overview",
            "orders",
            "catalog",
            "audit",
            "usage",
            "reports",
            "holds",
        ):
            assert actor.get("/api/admin/" + suffix).status_code in (403, 404)
    assert a.get(OPTIONS).json() == {"models": [MODEL]}
    assert post(b, KEYS, payload(b1, allowed_models=[MODEL])).status_code == 400
    assert post(b, KEYS, payload(b1, allowed_models=["*"])).status_code == 403
    one, two, other, remote = [
        invite(stack, gw, admin, name, cid)
        for admin, name, cid in ((a, "one", a1), (a, "two", a1), (a, "three", a2), (b, "four", b1))
    ]
    finance = invite(stack, gw, a, "accountant", role="finance")
    operator = invite(stack, gw, a, "operations", role="operator")
    assert finance.get(KEYS).status_code == 403 and finance.get(path(a1)).status_code == 403
    assert finance.get(CUSTOMERS).json()["total"] == 2
    assert policy(operator, a1, revision=1).status_code == 403
    for actor in (one, two, other, remote):
        for route in ("balance", "overview", "models", "usage", "orders", "guide", "ledger"):
            assert actor.get("/api/console/" + route).status_code == 403
    token = headers()
    data = payload(a1, allowed_models=[MODEL], rpm_limit=6, concurrency_limit=2)
    admin_key = post(operator, KEYS, data, token).json()
    assert post(operator, KEYS, data, token).json()["plaintext"] is None
    assert (
        post(
            b, KEYS, data | dict(customer_id=b1, allowed_models=["exercise-b-model"]), token
        ).status_code
        == 200
    )
    body = dict(name="项目", allowed_models=[MODEL])
    created = post(one, OWN, body, token).json()
    assert post(one, OWN, body, token).json()["plaintext"] is None
    assert post(two, OWN, body).status_code == 409
    assert two.get(OWN).json()["total"] == 2
    assert two.get("/api/console/key-summary").json()["remaining_keys"] == 0
    kid = admin_key["id"]
    count = len(rows(db, AdminIdempotencyRecord))
    for actor in (other, remote):
        assert actor.get(OWN + "/" + kid).status_code == 404
        assert post(actor, OWN + "/" + kid + "/revoke", dict(confirmed=True)).status_code == 404
    assert b.post(KEYS + "/" + kid + "/revoke", json={}).status_code == 404
    assert b.patch(KEYS + "/" + kid, json={"version": "x", "rpm_limit": 4}).status_code == 404
    assert len(rows(db, AdminIdempotencyRecord)) == count
    for key in (admin_key, created):
        with gw.client(key["plaintext"]) as api:
            assert api.get("/v1/models").status_code == 401
            assert (
                api.post("/v1/chat/completions", json={"model": MODEL, "messages": []}).status_code
                == 401
            )
    assert not fake_upstream.state.requests
    assert not rows(db, BalanceHold) and not rows(db, LedgerEntry, customer_id=UUID(a1))
    assert db.balance(UUID(a1)).balance_micro == 0
    assert post(two, OWN + "/" + kid + "/revoke", dict(confirmed=True)).status_code == 200
    assert one.get("/api/console/key-summary").json()["remaining_keys"] == 1
    after = s.get(OVERVIEW).json()
    for field in ("customer_count", "key_count", "recent_customers", "enabled_customers"):
        assert before[field] == after[field]
    assert s.get(CUSTOMERS, params={"q": "同名"}).json()["total"] == 0
    assert s.get("/api/admin/funds/" + a1).status_code == 404
    assert a1 not in s.get("/api/admin/audit", params={"page_size": 100}).text
    with gw.client() as api:
        assert api.get("/v1/models").status_code == 200
        balance = db.balance(gw.key.customer_id).balance_micro
        assert api.post("/v1/chat/completions", json=chat_body()).status_code == 200
        assert db.balance(gw.key.customer_id).balance_micro == balance - 474
        assert db.balance(UUID(a1)).reserved_micro == 0
    assert command(db, "customer", "list") == 1
    assert command(db, "--tenant", "aaa", "customer", "list") == 0
    result = capsys.readouterr().out
    assert a1 in result and a2 in result and b1 not in result
    assert command(db, "--tenant", "bbb", "key", "revoke", kid, "--operator", "local") == 1
    assert (
        command(
            db,
            "balance",
            "credit",
            "--customer",
            a1,
            "--operator",
            "local",
            "--amount",
            "1",
            "--reason",
            "no",
        )
        == 1
    )
    assert command(db, "--tenant", "test-self", "key", "list") == 0
    assert a1 not in capsys.readouterr().out
    assert a.post(CUSTOMERS + "/" + a1 + "/disable", json={}).status_code == 200
    assert a.post(CUSTOMERS + "/" + a1 + "/enable", json={}).status_code == 200
    assert one.get(OWN).status_code == two.get(OWN).status_code == 401
    assert other.get(OWN).status_code == remote.get(OWN).status_code == 200
    monkeypatch.setenv("MT_B_TENANTS", "{}")
    assert a.get(CUSTOMERS).status_code == 403 and remote.get(OWN).status_code == 401
    assert s.get(OVERVIEW).status_code == 200
    assert not a.get("/api/admin/users", params={"role": "customer"}).json()["items"]


def test_constraints_limit_and_rollback(mixed, db, monkeypatch):
    _, _, _, _, a, b, a1, a2, b1, _ = mixed
    tid = UUID(b.get("/api/auth/me").json()["tenant_id"])
    data = payload(a1, allowed_models=[MODEL], rpm_limit=6, concurrency_limit=2)
    key = post(a, KEYS, data).json()

    async def mutate(repo, stmt):
        async with repo._sessions.begin() as session:
            await session.execute(stmt)

    for stmt in [
        update(ApiKey).where(ApiKey.id == UUID(key["id"])).values(customer_id=UUID(a2)),
        update(CustomerPolicy)
        .where(CustomerPolicy.customer_id == UUID(a1))
        .values(tenant_id=tid, customer_id=UUID(b1)),
        update(CustomerBalance)
        .where(CustomerBalance.customer_id == UUID(a1))
        .values(balance_micro=1),
        CustomerPolicy.__table__.insert().values(
            tenant_id=tid,
            customer_id=UUID(a2),
            allowed_models=[MODEL],
            self_service=True,
            rpm_limit=1,
            concurrency_limit=1,
            max_keys=1,
            revision=1,
        ),
    ]:
        with pytest.raises(IntegrityError):
            db.run(lambda repo, stmt=stmt: mutate(repo, stmt))
    prior = [len(rows(db, t)) for t in (Customer, CustomerBalance, AdminIdempotencyRecord)]

    def fail(*args, **kwargs):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record_audit", fail)
        assert post(a, CUSTOMERS, {"name": "回滚"}).status_code == 500
    assert prior == [len(rows(db, t)) for t in (Customer, CustomerBalance, AdminIdempotencyRecord)]
    total = len(rows(db, User))
    for i in range(6):
        body = recipient("unused" + str(i)) | dict(role="customer", customer_id=a1)
        body["username" if i % 2 else "email"] = "bbb" if i % 2 else "bbb@example.org"
        r = a.post(INVITES, json=body)
        assert r.status_code == (409 if i < 5 else 429)
        assert "bbb" not in r.text and str(tid) not in r.text
    assert len(rows(db, User)) == total
    events = rows(db, AuditEvent, action="invitation.denied")
    assert len(events) == 6 and all(not e.details and e.result == "failure" for e in events)
    assert b.post(INVITES, json=recipient("fresh") | dict(role="operator")).status_code == 200


def test_last_slot_with_cli(mixed, db, capsys):
    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL cross-entry lock race")
    stack, gw, _, _, a, _, cid, _, _, _ = mixed
    member = invite(stack, gw, a, "race-member", cid)
    assert policy(a, cid, revision=1, max_keys=1, allowed_models=[MODEL]).status_code == 200

    def cli():
        return (
            command(
                db,
                "--tenant",
                "aaa",
                "key",
                "issue",
                "--operator",
                "local",
                "--customer",
                cid,
                "--name",
                "test",
                "--models",
                MODEL,
                "--rpm",
                "6",
                "--concurrency",
                "2",
            )
            == 0
        )

    def admin():
        return (
            post(
                a, KEYS, payload(cid, allowed_models=[MODEL], rpm_limit=6, concurrency_limit=2)
            ).status_code
            == 200
        )

    def enterprise():
        return post(member, OWN, dict(name="项目", allowed_models=[MODEL])).status_code == 200

    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda f: f(), (cli, admin, enterprise)))
    capsys.readouterr()
    assert sum(results) == 1
    assert len(rows(db, ApiKey, customer_id=UUID(cid))) == 1


def test_disabled_scope_and_empty_collection(mixed, db, monkeypatch):
    stack, gw, root, s, a, b, cid, _, _, _ = mixed
    tenant = a.get("/api/auth/me").json()["tenant_id"]
    member = invite(stack, gw, a, "exercise-member", cid)
    pending = (
        a.post(INVITES, json=dict(**recipient("pending"), role="customer", customer_id=cid))
        .json()["link"]
        .split("#token=")[1]
    )
    with monkeypatch.context() as m:
        m.setenv("MT_B_TENANTS", json.dumps({tenant: []}))
        assert a.get(OPTIONS).json() == {"models": []}
        assert member.get("/api/console/key-summary").json()["allowed_models"] == []
        assert post(member, OWN, dict(name="one", allowed_models=[MODEL])).status_code == 400
        assert policy(a, cid, revision=1, allowed_models=[MODEL]).status_code == 409
        m.setenv("MT_B_TENANTS", json.dumps({tenant: ["*"]}))
        assert a.get(CUSTOMERS).status_code == 403
    endpoint = "/api/platform/tenants/" + tenant
    revision = root.get(endpoint).json()["revision"]
    for op in ("disable", "enable"):
        response = post(
            root, endpoint + "/" + op, dict(confirmed=True, reason="test", revision=revision)
        )
        assert response.status_code == 200
        revision = response.json()["revision"]
        assert a.get(CUSTOMERS).status_code == member.get(OWN).status_code == 401
        assert b.get(KEYS).status_code == s.get(OVERVIEW).status_code == 200
    assert (
        member.post(
            ACTIVATE, json=dict(token=pending, password=secrets.token_urlsafe(20))
        ).status_code
        == 400
    )
    assert command(db, "--tenant", "missing", "key", "list") == 1


def test_concurrent_retry_and_disable(mixed, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL transaction ordering")
    stack, gw, _, _, a, _, cid, _, _, _ = mixed
    member = invite(stack, gw, a, "racing", cid)
    token = headers()
    data = dict(name="shared", allowed_models=[MODEL])

    def issue_once(_):
        response = post(member, OWN, data, token)
        assert response.status_code == 200
        return response.json()

    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(issue_once, range(3)))
        assert (
            len({r["id"] for r in results}) == 1 and sum(bool(r["plaintext"]) for r in results) == 1
        )
        pending = (
            a.post(INVITES, json=dict(**recipient("activating"), role="customer", customer_id=cid))
            .json()["link"]
            .split("#token=")[1]
        )
        target = stack.enter_context(client(gw))
        activation = pool.submit(
            target.post, ACTIVATE, json=dict(token=pending, password=secrets.token_urlsafe(24))
        )
        issuance = pool.submit(post, member, OWN, data)
        disable = pool.submit(a.post, CUSTOMERS + "/" + cid + "/disable", json={})
        assert disable.result().status_code == 200
        assert activation.result().status_code in (200, 400)
        status = issuance.result().status_code
        assert status in (200, 401, 403)
    assert len(rows(db, ApiKey, customer_id=UUID(cid))) == 1 + int(status == 200)
    assert member.get(OWN).status_code == 401
