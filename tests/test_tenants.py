"""MT-A: exercise real endpoints, separate cookies and independent code delivery."""

import asyncio
import secrets
from contextlib import closing
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core import audit
from app.db.models import Customer, User
from scripts.gwctl import main_async
from tests.mt_seed import SELF
from tests.test_web_auth import ORIGIN

BASE = "/api/platform/tenants"
LOGIN = "/api/auth/login"
ACTIVATE = "/api/auth/activate"
MEMBERS = "/api/admin/users"
INVITES = "/api/admin/invitations"


def client(gateway):
    c = httpx.Client(base_url=gateway.url)
    c.headers.update(
        {"Origin": ORIGIN, "X-CSRF-Token": c.get("/api/auth/csrf").json()["csrf_token"]}
    )
    return closing(c)


@pytest.fixture
def platform(gateway_factory, db, monkeypatch):
    gateway = gateway_factory(web_origin=ORIGIN)
    password = secrets.token_urlsafe(20)
    monkeypatch.setattr("getpass.getpass", lambda _: password)
    args = [
        "user",
        "bootstrap-platform",
        "--username",
        "platform",
        "--email",
        "p@example.org",
        "--operator",
        "local",
    ]
    assert asyncio.run(main_async(args, db.url)) == 0
    assert asyncio.run(main_async(args, db.url)) == 1
    with client(gateway) as c:
        assert (
            c.post(LOGIN, json=dict(login="platform", password=password)).json()["role"]
            == "platform_admin"
        )
        yield gateway, c


def post(c, path, token=None, **data):
    return c.post(
        path,
        json=dict(confirmed=True, reason="test", **data),
        headers={"Idempotency-Key": token or str(uuid4())},
    )


def create(c, code):
    key = str(uuid4())
    params = dict(name="同名租户", code=code)
    row = post(c, BASE, key, **params).json()
    assert row["status"] == "disabled"
    assert post(c, BASE, key, **params).json() == {"id": row["id"], "replayed": True}
    assert post(c, BASE, key, name="other", code=code).status_code == 409
    path = f"{BASE}/{row['id']}"
    assert post(c, path + "/enable", revision=1).json()["revision"] == 2
    assert post(c, path + "/disable", revision=1).status_code == 409
    return path


def recipient(name):
    return dict(username=name, email=name + "@example.org", display_name=name)


def issue(c, path, name, revision=2):
    token = str(uuid4())
    data = dict(**recipient(name), revision=revision, resend=revision != 2)
    endpoint = path + "/first-admin-invitations"
    result = post(c, endpoint, token, **data).json()
    replay = post(c, endpoint, token, **data).json()
    assert replay["replayed"] and "link" not in replay
    return result["link"].split("#token=")[1]


def deliver(db, monkeypatch, capsys, name, revision=3):
    args = [
        "user",
        "first-admin-code",
        "--tenant",
        name,
        "--username",
        name,
        "--email",
        name + "@example.org",
        "--revision",
        str(revision),
        "--operator",
        "independent",
    ]
    monkeypatch.setattr("builtins.input", lambda _: name + "/" + name)
    capsys.readouterr()
    assert asyncio.run(main_async(args, db.url)) == 0
    code = capsys.readouterr().out.strip()
    assert len(code) == 32
    assert asyncio.run(main_async(args, db.url)) == 1
    assert code not in db.dump_text()
    return code


def test_platform_isolation(platform, db, monkeypatch, capsys):
    gw, c = platform
    for path in (
        MEMBERS,
        "/api/admin/workspace",
        "/api/console/workspace",
        "/api/admin/audit",
        "/api/admin/overview",
    ):
        assert c.get(path).status_code == 403
    assert post(c, BASE, name="second", code="second", self_operated=True).status_code == 409
    a, b = create(c, "aaa"), create(c, "bbb")
    assert c.get(BASE, params=dict(q="同名", page_size=1)).json()["total"] == 2
    assert c.get("/api/platform/workspace").json()["total"] == 3
    old = issue(c, a, "aaa")
    first = deliver(db, monkeypatch, capsys, "aaa")
    ta = issue(c, a, "aaa", 3)
    tb = issue(c, b, "bbb")
    ca = deliver(db, monkeypatch, capsys, "aaa", 4)
    cb = deliver(db, monkeypatch, capsys, "bbb")
    assert all(secret not in db.dump_text() for secret in (first, old, ta, tb, ca, cb))
    assert "example.org" not in c.get(a).text
    password = secrets.token_urlsafe(20)
    with client(gw) as alice, client(gw) as bob:
        for token, code in [(old, first), (ta, first), (ta, cb), (ta, None), (tb, ca)]:
            assert (
                alice.post(
                    ACTIVATE, json=dict(token=token, password=password, activation_code=code)
                ).status_code
                == 400
            )
        for who, token, code, name in [(alice, ta, ca, "aaa"), (bob, tb, cb, "bbb")]:
            data = dict(token=token, password=password, activation_code=code)
            assert who.post(ACTIVATE, json=data).status_code == 200
            assert who.post(ACTIVATE, json=data).status_code == 400
            assert (
                who.post(LOGIN, json=dict(login=name, password=password)).json()["business_open"]
                is False
            )
            for path in (
                BASE,
                "/api/admin/customers",
                "/api/admin/customer-options",
                "/api/admin/overview",
                "/api/admin/catalog",
                "/api/admin/ledger",
                "/api/admin/audit",
                "/api/admin/reconciliation/runs",
                "/api/console/balance",
            ):
                assert who.get(path, headers={"X-Tenant-ID": str(SELF)}).status_code == 403
        assert (
            post(c, a + "/first-admin-invitations", revision=5, **recipient("hijack")).status_code
            == 409
        )
        res = alice.post(INVITES, json=dict(**recipient("ops"), role="operator"))
        assert res.status_code == 200
        link = res.json()["link"].split("#token=")[1]
        assert bob.get(MEMBERS, params={"q": "ops"}).json()["total"] == 0
        assert bob.get(INVITES).json()["total"] == 1
        target = alice.get(MEMBERS, params={"q": "ops"}).json()["items"][0]["id"]
        for op in ["disable", "enable", "reset-link"]:
            assert bob.post(f"{MEMBERS}/{target}/{op}").status_code == 404
        assert c.get(a).json()["accounts"] == 2
        assert post(c, a + "/disable", revision=5).status_code == 200
        assert alice.get(MEMBERS).status_code == 401
        assert bob.get(MEMBERS).status_code == 200
        assert post(c, a + "/enable", revision=6).status_code == 200
        assert alice.get(MEMBERS).status_code == 401
        assert alice.post(ACTIVATE, json=dict(token=link, password=password)).status_code == 400
        assert alice.post(LOGIN, json=dict(login="aaa", password=password)).status_code == 200
        assert (
            alice.post(INVITES, json=dict(**recipient("bad"), role="platform_admin")).status_code
            == 400
        )


def test_rollback_and_deny(platform, db, monkeypatch):
    gw, c = platform

    def fail(*args):
        raise SQLAlchemyError()

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record_audit", fail)
        assert post(c, BASE, name="rollback", code="rollback").status_code == 503
    assert c.get(BASE, params={"q": "rollback"}).json()["total"] == 0
    with client(gw) as anonymous:
        assert anonymous.get(BASE).status_code == 401
    assert (
        c.post(
            BASE,
            json=dict(name="x", code="new", confirmed=True, reason="x"),
            headers={"Origin": "https://example.invalid"},
        ).status_code
        == 403
    )
    key = gw.key
    with gw.client() as api:
        assert api.get("/v1/models").status_code == 200
        assert post(c, f"{BASE}/{SELF}/disable", revision=1).status_code == 200
        assert api.get("/v1/models").status_code == 401
        assert c.get(BASE).status_code == 200
        assert post(c, f"{BASE}/{SELF}/enable", revision=2).status_code == 200
        assert api.get("/v1/models").status_code == 200
    tid = UUID(create(c, "external").split("/")[-1])

    async def rebind(repo):
        async with repo._sessions.begin() as session:
            await session.execute(
                update(Customer).where(Customer.id == key.customer_id).values(tenant_id=tid)
            )

    with pytest.raises(SQLAlchemyError):
        db.run(rebind)

    async def cross(repo):
        async with repo._sessions.begin() as session:
            session.add(
                User(
                    tenant_id=tid,
                    customer_id=key.customer_id,
                    role="customer",
                    status="invited",
                    username="t",
                    username_normalized="t",
                    display_name="t",
                    email="t@example.org",
                    email_normalized="t@example.org",
                )
            )

    with pytest.raises(IntegrityError):
        db.run(cross)


def test_activation_disable_and_login_races(platform, db, monkeypatch, capsys):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    def race(left, right):
        barrier = Barrier(2)

        def run(fn):
            barrier.wait(timeout=10)
            return fn()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, (left, right)))

    gw, c = platform
    path = create(c, "race")

    def invite():
        return post(c, path + "/first-admin-invitations", revision=2, **recipient("race"))

    attempts = race(invite, invite)
    assert sorted(r.status_code for r in attempts) == [200, 409]
    token = next(r for r in attempts if r.is_success).json()["link"].split("#token=")[1]
    code = deliver(db, monkeypatch, capsys, "race")
    password = secrets.token_urlsafe(20)
    with client(gw) as left, client(gw) as right:

        def activate(c):
            return c.post(ACTIVATE, json=dict(token=token, password=password, activation_code=code))

        assert sorted(
            r.status_code for r in race(lambda: activate(left), lambda: activate(right))
        ) == [200, 400]

        def login():
            return left.post(LOGIN, json=dict(login="race", password=password))

        auth, stop = race(login, lambda: post(c, path + "/disable", revision=4))
        assert auth.status_code in (200, 401) and stop.status_code == 200
        assert left.get(MEMBERS).status_code == 401
        assert login().status_code == 401
        assert post(c, path + "/enable", revision=5).status_code == 200
        assert left.get(MEMBERS).status_code == 401
        assert login().status_code == 200
        invite = left.post(INVITES, json=dict(**recipient("other"), role="super_admin"))
        link = invite.json()["link"].split("#token=")[1]
        assert right.post(ACTIVATE, json=dict(token=link, password=password)).status_code == 200
        assert right.post(LOGIN, json=dict(login="other", password=password)).status_code == 200
        a, b = [x.get("/api/auth/me").json()["id"] for x in (left, right)]
        responses = race(
            lambda: left.post(f"{MEMBERS}/{b}/reset-link"),
            lambda: right.post(f"{MEMBERS}/{a}/disable"),
        )
        assert sorted(r.status_code for r in responses) == [200, 401]
        assert sorted(x.get(MEMBERS).status_code for x in (left, right)) == [200, 401]


def test_missing_transition_binding(platform, db, monkeypatch):
    gw, c = platform
    monkeypatch.delenv("MT_ISOLATED_TENANT_ID")
    assert c.get(BASE).status_code == 200
    with gw.client() as api:
        assert api.get("/v1/models").status_code == 401
    assert asyncio.run(main_async(["customer", "list"], db.url)) == 1


def test_scoped_recovery_with_no_active_admin(platform, db, monkeypatch, capsys):
    from sqlalchemy import select

    from app.db.models import AuditEvent, Tenant

    gw, admin = platform
    path = create(admin, "rescue")
    token = issue(admin, path, "rescue")
    code = deliver(db, monkeypatch, capsys, "rescue")
    password = secrets.token_urlsafe(24)
    args = [
        "user",
        "recover-admin",
        "--tenant",
        "rescue",
        "--username",
        "rescue",
        "--reason",
        "test",
        "--operator",
        "local",
        "--restore-inactive",
    ]
    monkeypatch.setattr("builtins.input", lambda _: "rescue/rescue")
    assert asyncio.run(main_async(args, db.url)) == 1
    with client(gw) as member:
        assert (
            member.post(
                ACTIVATE, json=dict(token=token, password=password, activation_code=code)
            ).status_code
            == 200
        )
        assert member.post(LOGIN, json=dict(login="rescue", password=password)).status_code == 200
        assert asyncio.run(main_async(args, db.url)) == 1

        async def disable(repo):
            async with repo._sessions.begin() as s:
                t = await s.scalar(select(Tenant).where(Tenant.code == "rescue"))
                await s.execute(
                    update(User)
                    .where(User.id == t.first_admin_id)
                    .values(status="disabled", password_hash=None)
                )

        db.run(disable)
        assert post(admin, path + "/disable", revision=4).status_code == 200
        replacement = secrets.token_urlsafe(24)
        monkeypatch.setattr("getpass.getpass", lambda _: replacement)
        monkeypatch.setattr("builtins.input", lambda _: "rescue")
        assert asyncio.run(main_async(args[:-1], db.url)) == 1
        monkeypatch.setattr("builtins.input", lambda _: "rescue/rescue")
        assert asyncio.run(main_async(args, db.url)) == 0
        assert (
            member.post(LOGIN, json=dict(login="rescue", password=replacement)).status_code == 401
        )
        assert post(admin, path + "/enable", revision=5).status_code == 200
        assert member.get(MEMBERS).status_code == 401
        assert (
            member.post(LOGIN, json=dict(login="rescue", password=replacement)).status_code == 200
        )

        async def proof(repo):
            async with repo._sessions() as s:
                row = (
                    await s.scalars(
                        select(AuditEvent).where(AuditEvent.action == "user.recover_admin")
                    )
                ).one()
                assert row.identity_scope == path.split("/")[-1] and row.details["restore_inactive"]

        db.run(proof)


def test_legacy_audit_scope_and_tenant_write_denial(platform, db, monkeypatch, capsys):
    from app.db.models import AuditEvent
    from tests.test_web_auth import seed

    gw, admin = platform
    path = create(admin, "visitor")
    token = issue(admin, path, "visitor")
    code = deliver(db, monkeypatch, capsys, "visitor")
    password = secrets.token_urlsafe(20)

    async def unassigned(repo):
        async with repo._sessions.begin() as s:
            s.add(
                AuditEvent(
                    operator="unknown",
                    action="balance.credit",
                    object_type="customer",
                    object_id="unscoped",
                )
            )

    db.run(unassigned)
    with client(gw) as s, client(gw) as a:
        assert (
            a.post(
                ACTIVATE, json=dict(token=token, password=password, activation_code=code)
            ).status_code
            == 200
        )
        assert a.post(LOGIN, json=dict(login="visitor", password=password)).status_code == 200
        assert s.post(LOGIN, json=seed(db, "super_admin")[0]).status_code == 200
        assert s.get(MEMBERS, params={"q": "visitor"}).json()["total"] == 0
        assert s.get(INVITES).json()["total"] == 0
        events = s.get("/api/admin/audit", params={"page_size": 100}).json()
        assert events["total"] >= 1
        assert all(
            row["object_id"] != "unscoped"
            and not row["action"].startswith("tenant.")
            and row["object_id"] != path.split("/")[-1]
            for row in events["items"]
        )
        assert asyncio.run(main_async(["audit", "list"], db.url)) == 0
        output = capsys.readouterr().out
        assert "unscoped" not in output and "tenant.first_code" not in output
        for endpoint, data in [
            ("customers", {"name": "denied"}),
            ("upstream-balances", {"amount": "2"}),
            (
                "funds/preview",
                {
                    "action": "credit",
                    "amount": "1",
                    "reason": "test",
                    "customer_id": str(gw.key.customer_id),
                },
            ),
        ]:
            assert (
                a.post(
                    "/api/admin/" + endpoint,
                    headers={"Idempotency-Key": str(uuid4()), "X-Tenant-ID": str(SELF)},
                    json=data,
                ).status_code
                == 403
            )
        monkeypatch.setenv("MT_ISOLATED_TENANT_ID", path.split("/")[-1])
        assert s.get("/api/admin/overview").status_code == 403
        assert a.get("/api/admin/overview").status_code == 403
        with gw.client() as api:
            assert api.get("/v1/models").status_code == 401


def test_legacy_environment_gate():
    from sqlalchemy.engine import make_url

    from app.core.tenancy import isolated

    assert isolated(make_url("postgresql+asyncpg://127.0.0.1/offline_test"))
    assert not isolated(make_url("postgresql+asyncpg://127.0.0.1/business"))
    assert not isolated(make_url("postgresql+asyncpg://example.invalid/offline_test"))
    assert not isolated(make_url("sqlite+aiosqlite:///business.sqlite3"))
