"""Web account management against the migrated test database and real cookie auth."""

import asyncio
import secrets
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api import admin, auth
from app.core import audit, invitations
from app.core.errors import GatewayError
from app.core.login_limiter import LoginLimiter
from app.core.passwords import hash_password
from app.db.models import AuditEvent, User, UserInvitation, utcnow
from app.db.repo import Repository
from app.db.session import create_engine, create_session_factory
from tests.mt_seed import SELF

ORIGIN = "https://example.test"
INVITES = "/api/admin/invitations"
USERS = "/api/admin/users"
ACTIVATE = "/api/auth/activate"
RESET = "/api/auth/reset-password"
OPTIONS = "/api/admin/customer-options"


@pytest.fixture
async def web(db):
    engine = create_engine(db.url)
    app = FastAPI()
    app.state.sessions = create_session_factory(engine)
    app.state.login_limiter = LoginLimiter()
    app.state.invite_limiter = LoginLimiter()
    app.state.web_origin = ORIGIN
    app.include_router(auth.router)
    app.include_router(admin.router)

    @app.exception_handler(GatewayError)
    async def error(_, exc):
        return exc.to_response()

    try:
        yield app
    finally:
        await engine.dispose()


async def browser(web):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url=ORIGIN)
    token = (await client.get("/api/auth/csrf")).json()["csrf_token"]
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": token})
    return client


async def login(client, name, password):
    return await client.post("/api/auth/login", json={"login": name, "password": password})


async def signed_in(web, role, name):
    password = secrets.token_urlsafe(24)
    user = User(
        tenant_id=SELF,
        username=name,
        username_normalized=name,
        email=name + "@example.test",
        email_normalized=name + "@example.test",
        display_name=name,
        status="active",
        password_hash=await hash_password(password),
        role=role,
        password_changed_at=utcnow(),
    )
    async with web.state.sessions.begin() as session:
        session.add(user)
    client = await browser(web)
    assert (await login(client, name, password)).status_code == 200
    return client, str(user.id)


def identity(name, role="finance", customer=None):
    return dict(
        username=name,
        email=name + "@example.test",
        display_name=name,
        role=role,
        customer_id=str(customer) if customer else None,
    )


async def issue(client, body):
    response = await client.post(INVITES, json=body)
    assert response.status_code == 200
    link = response.json()["link"]
    assert link.startswith(ORIGIN + "/activate#token=")
    return link.split("#token=")[1]


async def test_roles_and_filters(web):
    root, root_id = await signed_in(web, "super_admin", "root")
    op, _ = await signed_in(web, "operator", "ops")
    finance, _ = await signed_in(web, "finance", "accounts")
    anonymous = await browser(web)
    for path in (OPTIONS, USERS, INVITES):
        assert (await anonymous.get(path)).status_code == 401
        assert (await finance.get(path)).status_code == 403
    for action in ("disable", "reset-link"):
        assert (await root.post(f"{USERS}/{root_id}/{action}")).status_code == 403
        assert (await op.post(f"{USERS}/{root_id}/{action}")).status_code == 404
    assert (await op.post(INVITES, json=identity("admin"))).status_code == 403
    await issue(root, identity("admin"))
    hidden = (await root.get(INVITES)).json()["items"][0]
    assert (await op.post(f"{INVITES}/{hidden['id']}/revoke")).status_code == 404
    assert (await op.post(INVITES, json={"user_id": hidden["user_id"]})).status_code == 404
    repo = Repository(web.state.sessions)
    customer = await repo.create_customer("北方")
    other = await repo.create_customer("南方")
    await repo.set_customer_status(other.id, False)
    for q in ("方", str(customer.id)):
        assert (await op.get(OPTIONS, params={"q": q})).json() == {
            "items": [{"id": str(customer.id), "name": "北方"}],
            "total": 1,
        }
    assert (await op.post(INVITES, json=identity("x", "customer", other.id))).status_code == 404
    assert (
        await root.post(INVITES, json=identity("x", "operator", customer.id))
    ).status_code == 400
    for name in ("one", "two"):
        await issue(op, identity(name, "customer", customer.id))
    assert (
        await op.post(INVITES, json=identity("ONE", "customer", customer.id))
    ).status_code == 409
    for path in (USERS, INVITES):
        page = (await op.get(path, params={"page_size": 1, "page": 2})).json()
        assert page["total"] == 2 and len(page["items"]) == 1
        assert (await op.get(path, params={"role": "finance"})).json()["total"] == 0
        assert (await op.get(path, params={"q": "ONE"})).json()["total"] == 1
    del op.headers["X-CSRF-Token"]
    assert (
        await op.post(INVITES, json=identity("new", "customer", customer.id))
    ).status_code == 403


async def test_single_use_reset_and_reenable(web):
    root, actor = await signed_in(web, "super_admin", "root")
    client = await browser(web)
    token = await issue(root, identity("new"))
    password = secrets.token_urlsafe(24)
    body = dict(token=token, password=password)
    assert (await client.post(RESET, json=body)).status_code == 400
    responses = await asyncio.gather(*(client.post(ACTIVATE, json=body) for _ in range(2)))
    assert sorted(r.status_code for r in responses) == [200, 400]
    assert (await login(client, "new", password)).status_code == 200
    listing = await root.get(INVITES, params={"status": "used"})
    assert token not in listing.text and "token_hash" not in listing.text
    uid = listing.json()["items"][0]["user_id"]
    path = USERS + "/" + uid
    response = await root.post(path + "/reset-link")
    reset = response.json()["link"].split("#token=")[1]
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await login(client, "new", password)).status_code == 401
    assert (await root.post(path + "/disable")).status_code == 200
    assert (await root.post(path + "/enable")).status_code == 200
    assert (await login(client, "new", password)).status_code == 401
    assert (await client.post(RESET, json=dict(body, token=reset))).status_code == 400
    fresh = (await root.post(path + "/reset-link")).json()["link"].split("#token=")[1]
    new_password = secrets.token_urlsafe(24)
    assert (
        await client.post(RESET, json=dict(token=fresh, password=new_password))
    ).status_code == 200
    assert (await login(client, "new", new_password)).status_code == 200
    async with web.state.sessions() as session:
        assert (await session.get(User, UUID(uid))).password_hash != new_password
        assert token not in await session.scalars(select(UserInvitation.token_hash))
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "invitation.issue"))
        ).all()
        assert len(events) == 3 and all(
            e.operator == actor and token not in str(e.details) for e in events
        )


async def test_reissue_revoke_expiry_and_rollback(web, monkeypatch):
    root, _ = await signed_in(web, "super_admin", "root")
    body = dict(token=await issue(root, identity("new")), password=secrets.token_urlsafe(24))
    user = (await root.get(USERS, params={"status": "invited"})).json()["items"][0]
    reissue = {"user_id": user["id"]}
    second = await issue(root, reissue)
    assert (await root.post(ACTIVATE, json=body)).status_code == 400
    link = (await root.get(INVITES, params={"status": "pending"})).json()["items"][0]
    assert (await root.post(f"{INVITES}/{link['id']}/revoke")).status_code == 200
    assert (await root.post(ACTIVATE, json=dict(body, token=second))).status_code == 400
    body["token"] = await issue(root, reissue)
    with monkeypatch.context() as patch:
        patch.setattr(invitations, "utcnow", lambda: utcnow() + timedelta(hours=24))
        assert (await root.post(ACTIVATE, json=body)).status_code == 400

    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record_audit", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            await root.post(ACTIVATE, json=body)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            await issue(root, identity("rollback"))
    assert (await root.get(USERS, params={"q": "rollback"})).json()["total"] == 0
    assert (await root.post(ACTIVATE, json=body)).status_code == 200


async def test_customer_disable_invalidates_only_its_members(web):
    root, _ = await signed_in(web, "operator", "ops")
    repo = Repository(web.state.sessions)
    a = await repo.create_customer("A")
    b = await repo.create_customer("B")
    clients = []
    for name, customer in (("first", a), ("other", b)):
        client = await browser(web)
        clients.append(client)
        token = await issue(root, identity(name, "customer", customer.id))
        password = secrets.token_urlsafe(24)
        assert (
            await client.post(ACTIVATE, json=dict(token=token, password=password))
        ).status_code == 200
        assert (await login(client, name, password)).status_code == 200
        assert (await client.get(USERS)).status_code == 403
    pending = await issue(root, identity("pending", "customer", a.id))
    await repo.set_customer_status(a.id, False, operator="pytest")
    await repo.set_customer_status(a.id, True, operator="pytest")
    assert (await clients[0].get("/api/auth/me")).status_code == 401
    assert (await clients[1].get("/api/auth/me")).status_code == 200
    assert (
        await root.post(ACTIVATE, json=dict(token=pending, password=password))
    ).status_code == 400


async def test_mutual_disable_one_super_admin_survives(web):
    a, first = await signed_in(web, "super_admin", "first")
    b, second = await signed_in(web, "super_admin", "second")
    replies = await asyncio.gather(
        a.post(f"{USERS}/{second}/disable"), b.post(f"{USERS}/{first}/disable")
    )
    assert sorted(r.status_code for r in replies) == [200, 401]
    async with web.state.sessions() as db:
        assert len((await db.scalars(select(User).where(User.status == "active"))).all()) == 1
