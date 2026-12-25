import secrets
from datetime import timedelta

import httpx
import pytest

from app.api.auth import sessions
from app.core.login_limiter import LoginLimiter
from app.core.passwords import hash_password
from app.db.models import User, utcnow
from tests.mt_seed import SELF

ORIGIN = "http://localhost:5173"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"
LOGOUT = "/api/auth/logout"
CHANGE = "/api/auth/change-password"


def seed(db, role="customer", status="active"):
    customer = db.create_customer("customer A") if role == "customer" else None
    password = "口令" + secrets.token_urlsafe(20)

    async def create(repo):
        async with repo._sessions.begin() as s:
            s.add(
                User(
                    tenant_id=SELF,
                    username="Person",
                    username_normalized="person",
                    email="Person@example.org",
                    email_normalized="person@example.org",
                    display_name="测试用户",
                    password_hash=await hash_password(password)
                    if status in ("active", "disabled")
                    else None,
                    role=role,
                    status=status,
                    customer_id=customer,
                )
            )

    db.run(create)
    return {"login": " PERSON ", "password": password}, customer


def csrf(client):
    response = client.get("/api/auth/csrf")
    assert response.headers["cache-control"] == "no-store"
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]})


@pytest.fixture
def web(gateway_factory):
    return gateway_factory(web_origin=ORIGIN)


@pytest.mark.parametrize("role", ["customer", "finance", "super_admin", "operator"])
def test_workspace(web, db, role):
    credentials, customer = seed(db, role)
    with httpx.Client(base_url=web.url) as client:
        assert (
            client.get(ME, headers={"Authorization": f"Bearer {web.gateway_key}"}).status_code
            == 401
        )
        csrf(client)
        result = client.post(LOGIN, json=credentials)
        assert result.status_code == 200
        cookie = result.headers["set-cookie"].lower()
        assert all(v in cookie for v in ("httponly", "samesite=strict", "path=/api"))
        assert "secure" not in cookie
        identity = result.json()
        assert identity == client.get(ME).json()
        assert identity["role"] == role
        assert identity["customer_id"] == (str(customer) if customer else None)
        assert identity["customer_name"] == ("customer A" if customer else None)
        assert ("manage_users" in identity["permissions"]) == (role in ("super_admin", "operator"))
        assert identity["last_login_at"] and "password_hash" not in identity
        for path, allowed in [("admin", not customer), ("console", bool(customer))]:
            workspace = client.get(
                f"/api/{path}/workspace?role=super_admin&customer_id={web.key.customer_id}"
            )
            if allowed:
                assert workspace.json() == identity
            else:
                assert workspace.status_code == 403
        token = client.cookies[sessions.SESSION]
        assert (
            client.get("/v1/models", headers={"Cookie": f"{sessions.SESSION}={token}"}).status_code
            == 401
        )
        assert client.post(LOGOUT).status_code == 200
        assert sessions.SESSION not in client.cookies
        client.cookies.set(sessions.SESSION, token)
        assert client.get(ME).status_code == client.post(LOGOUT).status_code == 401
        dump = db.dump_text()
        assert credentials["password"] not in dump and token not in dump
        assert sessions.digest(token) in dump and "user.logout" in dump


def test_csrf_and_no_sensitive_errors(web, db):
    credentials, _ = seed(db)
    with httpx.Client(base_url=web.url) as client:
        assert client.post(LOGIN, json=credentials).status_code == 403
        csrf(client)
        for path, data in [
            (LOGIN, credentials),
            (LOGOUT, {}),
            (
                CHANGE,
                {
                    "current_password": credentials["password"],
                    "new_password": secrets.token_urlsafe(),
                },
            ),
        ]:
            for headers in [{"Origin": ORIGIN + "/"}, {"X-CSRF-Token": secrets.token_urlsafe()}]:
                assert client.post(path, headers=headers, json=data).status_code == 403
        response = client.post(LOGIN, json={**credentials, "role": "super_admin"})
        assert response.status_code == 400 and credentials["password"] not in response.text


def test_secure_cookie(gateway_factory, db):
    origin = "https://web.example.org"
    gateway = gateway_factory(web_origin=origin)
    credentials, _ = seed(db)
    with httpx.Client(base_url=gateway.url) as client:
        response = client.get("/api/auth/csrf")
        assert "Secure" in response.headers["set-cookie"]
        token = response.json()["csrf_token"]
        response = client.post(
            LOGIN,
            json=credentials,
            headers={"Origin": origin, "X-CSRF-Token": token, "Cookie": f"{sessions.CSRF}={token}"},
        )
        assert "Secure" in response.headers["set-cookie"]


def test_rotation_password_change_and_logout(web, db):
    credentials, _ = seed(db)
    with httpx.Client(base_url=web.url) as client, httpx.Client(base_url=web.url) as other:
        csrf(client)
        csrf(other)
        assert client.post(LOGIN, json=credentials).status_code == 200
        other.cookies.set(
            sessions.SESSION, client.cookies[sessions.SESSION], domain="127.0.0.1", path="/api"
        )
        assert (
            client.post(LOGIN, json={**credentials, "login": "person@EXAMPLE.ORG"}).status_code
            == 200
        )
        assert other.get(ME).status_code == 401
        other.cookies.clear()
        csrf(other)
        assert other.post(LOGIN, json=credentials).status_code == 200
        new = secrets.token_urlsafe()
        old = credentials["password"]
        for current, updated in [(new, new), (old, new[:11]), (old, new * 4), (old, new)]:
            result = client.post(
                CHANGE, json={"current_password": current, "new_password": updated}
            )
            assert result.status_code == (200 if current == old and updated == new else 400)
        assert other.get(ME).status_code == client.get(ME).status_code == 401
        assert client.post(LOGIN, json=credentials).status_code == 401
        assert client.post(LOGIN, json={**credentials, "password": new}).status_code == 200
        dump = db.dump_text()
        assert "user.change_password" in dump and old not in dump and new not in dump


def test_customer_disable_reenable(web, db):
    credentials, customer = seed(db)
    with httpx.Client(base_url=web.url) as client:
        csrf(client)
        assert client.post(LOGIN, json=credentials).status_code == 200
        db.run(lambda repo: repo.set_customer_status(customer, False))
        assert client.get(ME).status_code == client.post(LOGIN, json=credentials).status_code == 401
        db.run(lambda repo: repo.set_customer_status(customer, True))
        assert client.get(ME).status_code == 401
        assert client.post(LOGIN, json=credentials).status_code == 200


@pytest.mark.parametrize("status", ["disabled", "invited", "reset_required", "active"])
def test_login_failure(web, db, status):
    credentials, _ = seed(db, status=status)
    if status == "active":
        credentials["password"] = secrets.token_urlsafe()
    unknown = secrets.token_hex(16)
    with httpx.Client(base_url=web.url) as client:
        csrf(client)
        result = client.post(LOGIN, json=credentials)
        missing = client.post(LOGIN, json={**credentials, "login": unknown})
        assert result.status_code == missing.status_code == 401
        assert result.json() == missing.json()
        dump = db.dump_text()
        assert unknown not in dump and credentials["password"] not in dump
        assert "user.login" in dump and "failure" in dump


def test_expiry_boundaries(web, db, monkeypatch):
    credentials, _ = seed(db)
    now = utcnow()
    monkeypatch.setattr(sessions, "utcnow", lambda: now)
    monkeypatch.setattr("app.api.auth.utcnow", lambda: now)
    with httpx.Client(base_url=web.url) as client:
        csrf(client)
        assert client.post(LOGIN, json=credentials).status_code == 200
        now += timedelta(minutes=30)
        assert client.get(ME).status_code == 401
        assert client.post(LOGIN, json=credentials).status_code == 200
        for _ in range(35):
            now += timedelta(minutes=20)
            assert client.get(ME).status_code == 200
        now += timedelta(minutes=20)
        assert client.get(ME).status_code == 401


def test_rate_limit_normalization_and_reset(web):
    now = 0
    web.server.app.state.login_limiter = LoginLimiter(lambda: now)
    with httpx.Client(base_url=web.url) as client:
        csrf(client)
        for name in ["nobody", "Nobody", " NOBODY ", "nobody", "nobody"]:
            assert (
                client.post(
                    LOGIN, json={"login": name, "password": secrets.token_hex(3)}
                ).status_code
                == 401
            )
        now += 899
        data = {"login": "nobody", "password": secrets.token_hex(3)}
        result = client.post(LOGIN, json=data)
        assert result.status_code == 429 and result.headers["Retry-After"] == "1"
        now += 1
        assert client.post(LOGIN, json=data).status_code == 401


def test_source_limit_and_pending_slots():
    now = 0
    limiter = LoginLimiter(lambda: now)
    for i in range(30):
        assert limiter.reserve("source", str(i)) == 0
    assert limiter.reserve("source", "another") == 1
    for i in range(30):
        limiter.finish("source", str(i), failed=True)
    assert limiter.reserve("source", "another") == 900
    assert limiter.reserve("other", "another") == 0
    now += 900
    assert limiter.reserve("source", "another") == 0
