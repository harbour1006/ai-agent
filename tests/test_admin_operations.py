"""Stage 8B: exercise the real web session, transactions and gateway over loopback HTTP."""

import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import openai
import pytest
from sqlalchemy import event, select

from app.db.models import ApiKey, AuditEvent, Customer, CustomerBalance, User
from tests.conftest import chat_body
from tests.fixtures import upstream as fx
from tests.test_admission import wait_until
from tests.test_proxy import assert_openai_error
from tests.test_web_admin import ACTIVATE, INVITES, identity
from tests.test_web_auth import LOGIN, LOGOUT, ME, ORIGIN, csrf, seed

CUSTOMERS = "/api/admin/customers"
KEYS = "/api/admin/api-keys"
OPTIONS = "/api/admin/model-options"
OVERVIEW = "/api/admin/overview"
CHAT = "/v1/chat/completions"
MODEL = "deepseek-v4.1-flash"
HOLD = "fake-hold_stream"


@pytest.fixture
def web(gateway_factory):
    return gateway_factory(web_origin=ORIGIN, gate_default_concurrency=1, queue_timeout_seconds=10)


def login(client, credentials):
    csrf(client)
    assert client.post(LOGIN, json=credentials).status_code == 200


@pytest.fixture
def operator(web, db):
    with httpx.Client(base_url=web.url) as client:
        login(client, seed(db, "operator")[0])
        yield client


def rows(db, model, **filters):
    async def read(repo):
        async with repo._sessions() as session:
            return list(await session.scalars(select(model).filter_by(**filters)))

    return db.run(read)


def actions(db, target):
    return sorted(e.action for e in rows(db, AuditEvent, object_id=target, result="success"))


def headers():
    return {"Idempotency-Key": str(uuid4())}


def new_customer(client, name="演示企业"):
    response = client.post(CUSTOMERS, json={"name": name}, headers=headers())
    assert response.status_code == 200
    return response.json()["id"]


def payload(cid, **changes):
    return (
        dict(
            customer_id=cid,
            name="部署专用",
            allowed_models=[MODEL],
            rpm_limit=60,
            concurrency_limit=5,
        )
        | changes
    )


def issue(client, cid, **changes):
    response = client.post(KEYS, json=payload(cid, **changes), headers=headers())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert not data["replayed"] and bool(data["plaintext"])
    return data["id"], data["plaintext"]


def key_row(client, kid):
    result = client.get(KEYS, params={"q": kid}).json()
    assert result["total"] == 1
    return result["items"][0]


def edit(client, kid, **changes):
    version = key_row(client, kid)["version"]
    return client.patch(f"{KEYS}/{kid}", json={"version": version, **changes})


def toggle(client, path):
    response = client.post(path, json={})
    assert response.status_code == 200
    assert response.json()["ok"] is True


def assert_hidden(text, *values):
    # Don't let assertion rewriting print a credential or the database dump on failure.
    if any(value in text for value in values):
        pytest.fail("Sensitive material found in response, logs or storage", pytrace=False)


def test_creation_search_retry_and_storage(operator, db, access_logs, web, caplog):
    # aiosqlite DEBUG traces every SQL bound value, including the intentionally stored digest.
    caplog.set_level("INFO", logger="aiosqlite")
    actor = operator.get(ME).json()["id"]
    cid = new_customer(operator)
    customer_id = UUID(cid)
    assert rows(db, Customer, id=customer_id)[0].status == "active"
    assert db.balance(customer_id).available_micro == 0
    assert not db.ledger(customer_id)
    assert not rows(db, User, customer_id=customer_id)
    assert not rows(db, ApiKey, customer_id=customer_id)
    other = new_customer(operator)
    assert other != cid
    pages = [
        operator.get(
            CUSTOMERS, params={"q": "演示", "status": "active", "page": n, "page_size": 1}
        ).json()
        for n in (1, 2)
    ]
    assert all(p["total"] == 2 and p["page_size"] == 1 for p in pages)
    assert {p["items"][0]["id"] for p in pages} == {cid, other}
    assert operator.get(CUSTOMERS, params={"q": cid}).json()["total"] == 1
    for path in (CUSTOMERS, KEYS):
        assert operator.get(path).json()["page_size"] == 20
        assert operator.get(path, params={"page_size": 101}).status_code == 400
    options = operator.get(OPTIONS).json()
    assert set(options) == {"models"}
    assert set(options["models"]) == {m.id for m in web.settings.models}
    body = payload(cid, allowed_models=[MODEL, MODEL.upper()])
    token = headers()
    first = operator.post(KEYS, json=body, headers=token)
    assert first.status_code == 200
    kid, plaintext = first.json()["id"], first.json()["plaintext"]
    digest = hashlib.sha256(plaintext.encode()).hexdigest()
    retry = operator.post(KEYS, json=body, headers=token)
    assert retry.status_code == 200 and retry.json()["replayed"]
    assert retry.json()["id"] == kid and retry.json().get("plaintext") is None
    assert operator.post(KEYS, json=body | {"rpm_limit": 33}, headers=token).status_code == 409
    assert key_row(operator, kid)["allowed_models"] == [MODEL]
    assert (
        operator.get(KEYS, params={"q": "部署", "customer_id": cid, "status": "active"}).json()[
            "total"
        ]
        == 1
    )
    assert operator.get(KEYS, params={"customer_id": other}).json()["total"] == 0
    assert (
        edit(operator, kid, rpm_limit=7, concurrency_limit=2, allowed_models=[]).status_code == 200
    )
    for _ in range(2):
        toggle(operator, f"{KEYS}/{kid}/revoke")
    assert operator.get(KEYS, params={"customer_id": cid, "status": "revoked"}).json()["total"] == 1
    assert actions(db, cid) == ["customer.create"]
    assert actions(db, kid) == ["key.issue", "key.revoke", "key.update"]
    events = rows(db, AuditEvent, object_id=kid)
    assert all(e.operator == actor for e in events)
    details = next(e.details for e in events if e.action == "key.update")
    assert details == {
        "source": "web",
        "before": {"rpm_limit": 60, "concurrency_limit": 5, "allowed_models": [MODEL]},
        "after": {"rpm_limit": 7, "concurrency_limit": 2, "allowed_models": []},
    }
    for path in (KEYS, f"{CUSTOMERS}/{cid}", f"{KEYS}/{kid}/usage", OVERVIEW):
        response = operator.get(path)
        assert response.status_code == 200
        assert_hidden(
            response.text, plaintext, digest, "key_hash", "upstream_url", web.upstream_key
        )
    assert_hidden(retry.text, plaintext, digest)
    assert_hidden(db.dump_text(), plaintext, token["Idempotency-Key"])
    assert_hidden(access_logs.all_text(), plaintext, digest, web.upstream_key)


@pytest.mark.parametrize("role", ["finance", "customer", "operator", "super_admin"])
def test_admin_role_boundaries(web, db, role):
    cid, kid = str(web.key.customer_id), str(web.key.key_id)
    customer, key = f"{CUSTOMERS}/{cid}", f"{KEYS}/{kid}"
    manager = role in ("super_admin", "operator")
    with httpx.Client(base_url=web.url) as client:
        login(client, seed(db, role)[0])
        for path in (
            OVERVIEW,
            CUSTOMERS,
            customer,
            customer + "/usage",
            OPTIONS,
            KEYS,
            key + "/usage",
        ):
            key_only = path.startswith(KEYS) or path == OPTIONS
            allowed = manager or (role == "finance" and not key_only)
            response = client.get(path)
            assert response.status_code == (200 if allowed else 403), path
            if role == "finance":
                assert_hidden(response.text, kid, "test-key", "key_count", "api_keys", "key_prefix")
            if role == "operator":
                assert_hidden(
                    response.text, "cost_micro", "profit_micro", "upstream_url", "upstream_model"
                )
        if not manager:
            for method, path, body in writes(cid, kid):
                response = client.request(method, path, json=body, headers=headers())
                assert response.status_code == 403
                assert_hidden(response.text, kid, "test-key")
            return
        wildcard = payload(cid, allowed_models=["*"])
        expected = 200 if role == "super_admin" else 403
        assert client.post(KEYS, json=wildcard, headers=headers()).status_code == expected
        assert edit(client, kid, rpm_limit=20).status_code == 200
        assert key_row(client, kid)["allowed_models"] == ["*"]
        assert edit(client, kid, allowed_models=[MODEL]).status_code == 200
        assert edit(client, kid, allowed_models=["*"]).status_code == expected
        toggle(client, key + "/revoke")
        toggle(client, customer + "/disable")
        toggle(client, customer + "/enable")
        new_customer(client)


def writes(cid, kid):
    return [
        ("POST", CUSTOMERS, {"name": "业务"}),
        ("POST", KEYS, payload(cid)),
        ("PATCH", f"{KEYS}/{kid}", {"version": "stale", "rpm_limit": 3}),
        ("POST", f"{KEYS}/{kid}/revoke", {}),
        ("POST", f"{CUSTOMERS}/{cid}/disable", {}),
        ("POST", f"{CUSTOMERS}/{cid}/enable", {}),
    ]


def test_session_origin_csrf_and_validation(operator, web, db):
    cid, kid = str(web.key.customer_id), str(web.key.key_id)
    with web.client() as anonymous:
        csrf(anonymous)
        for path in (CUSTOMERS, KEYS, OPTIONS, OVERVIEW):
            assert anonymous.get(path).status_code == 401
        for method, path, body in writes(cid, kid):
            assert anonymous.request(method, path, json=body, headers=headers()).status_code == 401
            for forged in ({"Origin": "https://invalid.test"}, {"X-CSRF-Token": ""}):
                assert (
                    operator.request(
                        method, path, json=body, headers=headers() | forged
                    ).status_code
                    == 403
                )
    for path, body in ((CUSTOMERS, {"name": "业务"}), (KEYS, payload(cid))):
        assert operator.post(path, json=body).status_code == 400
        for bad in (
            {"operator": "other"},
            {"status": "active"},
            {"balance_micro": 1},
            {"name": " "},
            {"name": "x" * 201},
        ):
            assert operator.post(path, json=body | bad, headers=headers()).status_code == 400
    for change in (
        {"rpm_limit": True},
        {"concurrency_limit": 0},
        {"rpm_limit": 1.5},
        {"allowed_models": ["unknown"]},
        {"key_hash": "bad"},
    ):
        assert (
            operator.post(KEYS, json=payload(cid, **change), headers=headers()).status_code == 400
        )
        assert edit(operator, kid, **change).status_code == 400
    assert edit(operator, kid, customer_id=str(uuid4())).status_code == 400
    legacy = db.issue_key(UUID(cid), models=["retired-model"])
    assert edit(operator, str(legacy.key_id), rpm_limit=10).status_code == 200
    assert key_row(operator, str(legacy.key_id))["allowed_models"] == ["retired-model"]
    assert operator.post(LOGOUT).status_code == 200
    assert operator.get(KEYS).status_code == 401


def test_disable_reenable_invalidates_sessions_and_links(operator, web, db):
    cid = new_customer(operator)
    endpoint = f"{CUSTOMERS}/{cid}"
    active, secret = issue(operator, cid)
    revoked, old = issue(operator, cid, name="作废")

    def invite(name):
        response = operator.post(INVITES, json=identity(name, "customer", cid))
        assert response.status_code == 200
        return response.json()["link"].split("#token=")[1]

    password = secrets.token_urlsafe(24)
    with (
        httpx.Client(base_url=web.url) as browser,
        web.client(secret) as live,
        web.client(old) as dead,
    ):
        csrf(browser)
        assert (
            browser.post(
                ACTIVATE, json={"token": invite("member"), "password": password}
            ).status_code
            == 200
        )
        login(browser, {"login": "member", "password": password})
        pending = invite("pending")
        assert live.get("/v1/models").status_code == 200
        for _ in range(2):
            toggle(operator, endpoint + "/disable")
        assert live.get("/v1/models").status_code == 401
        assert browser.get(ME).status_code == 401
        assert operator.post(KEYS, json=payload(cid), headers=headers()).status_code == 409
        assert edit(operator, active, rpm_limit=10).status_code == 409
        assert operator.post(INVITES, json=identity("blocked", "customer", cid)).status_code in (
            404,
            409,
        )
        toggle(operator, f"{KEYS}/{revoked}/revoke")
        for _ in range(2):
            toggle(operator, endpoint + "/enable")
        assert browser.get(ME).status_code == 401
        assert (
            browser.post(ACTIVATE, json={"token": pending, "password": password}).status_code == 400
        )
        assert live.get("/v1/models").status_code == 200
        assert dead.get("/v1/models").status_code == 401
        assert edit(operator, revoked, rpm_limit=10).status_code == 409
    assert actions(db, cid) == ["customer.create", "customer.disable", "customer.enable"]


def test_issued_key_sdk_and_live_policy(operator, web, db, fake_upstream):
    cid = new_customer(operator)
    kid, secret = issue(operator, cid)
    with (
        web.client(secret) as client,
        openai.OpenAI(base_url=web.url + "/v1", api_key=secret, max_retries=0) as sdk,
    ):
        denied = client.post(CHAT, json=chat_body())
        assert assert_openai_error(denied, 402)["code"] == "insufficient_quota"
        db.credit(UUID(cid), 100_000_000)
        completion = sdk.chat.completions.create(**chat_body())
        assert completion.usage.completion_tokens == 50
        chunks = list(sdk.chat.completions.create(**chat_body(stream=True)))
        final = fx.stream_chunks()[-1]["usage"]["completion_tokens"]
        assert chunks[-1].usage.completion_tokens == final
        web.wait_idle(MODEL)
        records = db.wait_records(2)
        assert sorted((r.stream, r.completion_tokens) for r in records) == [
            (False, 50),
            (True, final),
        ]
        assert all(r.key_id == UUID(kid) and r.customer_id == UUID(cid) for r in records)
        assert 0 < db.balance(UUID(cid)).available_micro < 100_000_000
        stale = key_row(operator, kid)["version"]
        assert edit(operator, kid, allowed_models=[HOLD], rpm_limit=2).status_code == 200
        assert (
            operator.patch(f"{KEYS}/{kid}", json={"version": stale, "rpm_limit": 60}).status_code
            == 409
        )
        assert [m.id for m in sdk.models.list()] == [HOLD]
        assert (
            assert_openai_error(client.post(CHAT, json=chat_body()), 403)["code"]
            == "model_not_allowed"
        )
        limited = client.post(CHAT, json=chat_body(model=HOLD))
        assert assert_openai_error(limited, 429)["code"] == "rate_limit_exceeded"
        toggle(operator, f"{KEYS}/{kid}/revoke")
        assert (
            assert_openai_error(client.post(CHAT, json=chat_body()), 401)["code"]
            == "invalid_api_key"
        )
    assert len(fake_upstream.state.requests) == 2


@pytest.mark.parametrize("action", ["disable", "revoke"])
def test_edit_preserves_inflight_and_queue_rechecks(operator, web, db, fake_upstream, action):
    cid = new_customer(operator)
    db.credit(UUID(cid), 100_000_000)
    kid, secret = issue(operator, cid, allowed_models=[HOLD, MODEL])
    state = fake_upstream.state
    with web.client(secret) as client, ThreadPoolExecutor(2) as pool:
        holder = pool.submit(client.post, CHAT, json=chat_body(model=HOLD, stream=True))
        try:
            wait_until(lambda: len(state.requests) == 1)
            assert edit(operator, kid, concurrency_limit=1).status_code == 200
            limited = client.post(CHAT, json=chat_body())
            assert assert_openai_error(limited, 429)["code"] == "concurrency_limit_exceeded"
            assert edit(operator, kid, concurrency_limit=2).status_code == 200
            queued = pool.submit(client.post, CHAT, json=chat_body(model=HOLD))
            wait_until(lambda: web.gate_stats(HOLD).waiting == 1)
            toggle(
                operator,
                f"{CUSTOMERS}/{cid}/disable" if action == "disable" else f"{KEYS}/{kid}/revoke",
            )
        finally:
            state.hold.release()
        assert holder.result().status_code == 200
        assert assert_openai_error(queued.result(), 401)["code"] == "invalid_api_key"
    web.wait_idle(HOLD)
    assert len(state.requests) == 1


def test_audit_failure_aborts_business_and_idempotency(operator, db, web):
    cid, kid = str(web.key.customer_id), str(web.key.key_id)
    customer_token, key_token = headers(), headers()
    body = {"name": "回滚客户"}

    def fail(mapper, connection, target):
        raise RuntimeError("audit unavailable")

    event.listen(AuditEvent, "before_insert", fail)
    try:
        assert operator.post(CUSTOMERS, json=body, headers=customer_token).status_code >= 500
        assert operator.post(KEYS, json=payload(cid), headers=key_token).status_code >= 500
        assert edit(operator, kid, rpm_limit=1).status_code >= 500
        for path in (f"{KEYS}/{kid}/revoke", f"{CUSTOMERS}/{cid}/disable"):
            assert operator.post(path, json={}).status_code >= 500
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert not rows(db, Customer, name=body["name"])
    assert len(rows(db, CustomerBalance)) == 1
    assert rows(db, Customer)[0].status == "active"
    (key,) = rows(db, ApiKey)
    assert key.status == "active" and key.rpm_limit == 10000
    assert not actions(db, kid) and not actions(db, cid)
    for path, data, token in ((CUSTOMERS, body, customer_token), (KEYS, payload(cid), key_token)):
        response = operator.post(path, json=data, headers=token)
        assert response.status_code == 200 and not response.json()["replayed"]


@pytest.fixture
def peers(web, db, request):
    if not db.url.startswith("postgresql"):
        pytest.skip("row lock races require isolated PostgreSQL")
    credentials, _ = seed(db, "super_admin")
    with httpx.Client(base_url=web.url) as a, httpx.Client(base_url=web.url) as b:
        login(a, credentials)
        # Idempotency is actor-scoped. For state races use distinct actors as well as
        # distinct sessions, so the actor row lock cannot serialize the requests.
        if getattr(request, "param", None) == "distinct":
            invitation = a.post(INVITES, json=identity("second", "operator"))
            token = invitation.json()["link"].split("#token=")[1]
            password = secrets.token_urlsafe(24)
            csrf(b)
            assert b.post(ACTIVATE, json={"token": token, "password": password}).status_code == 200
            credentials = {"login": "second", "password": password}
        login(b, credentials)
        yield a, b


def race(left, right):
    start = Barrier(2, timeout=5)

    def run(fn):
        start.wait()
        return fn()

    with ThreadPoolExecutor(2) as pool:
        return list(pool.map(run, (left, right)))


@pytest.mark.parametrize("different", [False, True])
def test_postgres_retries(peers, db, different):
    a, b = peers
    cid = str(db.create_customer())
    for path, body, model, action in (
        (CUSTOMERS, {"name": "同名客户"}, Customer, "customer.create"),
        (KEYS, payload(cid), ApiKey, "key.issue"),
    ):
        token = headers()
        other = body | {"name": "另一名称"} if different else body
        before = len(rows(db, model))
        results = race(
            partial(a.post, path, json=body, headers=token),
            partial(b.post, path, json=other, headers=token),
        )
        assert sorted(r.status_code for r in results) == ([200, 409] if different else [200, 200])
        successes = [r.json() for r in results if r.status_code == 200]
        target = successes[0]["id"]
        assert all(r["id"] == target for r in successes)
        assert sum(not r["replayed"] for r in successes) == 1
        if path == KEYS:
            assert sum(bool(r.get("plaintext")) for r in successes) == 1
        assert len(rows(db, model)) == before + 1
        assert actions(db, target) == [action]
        winner = body if results[0].status_code == 200 else other
        retry = a.post(path, json=winner, headers=token).json()
        assert retry["replayed"] and retry["id"] == target and not retry.get("plaintext")


@pytest.mark.parametrize("peers", ["distinct"], indirect=True)
def test_postgres_revoke_vs_update(peers, db):
    a, b = peers
    kid, _ = issue(a, new_customer(a))
    path = f"{KEYS}/{kid}"
    patch = {"version": key_row(a, kid)["version"], "rpm_limit": 12}
    revoked, updated = race(
        lambda: a.post(path + "/revoke", json={}), lambda: b.patch(path, json=patch)
    )
    assert revoked.status_code == 200 and updated.status_code in (200, 409)
    key = rows(db, ApiKey, id=UUID(kid))[0]
    assert key.status == "revoked" and key.revoked_at
    assert key.rpm_limit == (12 if updated.status_code == 200 else 60)
    assert edit(a, kid, rpm_limit=15).status_code == 409
    assert actions(db, kid) == ["key.issue", "key.revoke"] + (
        ["key.update"] if updated.status_code == 200 else []
    )


@pytest.mark.parametrize("peers", ["distinct"], indirect=True)
def test_postgres_disable_vs_issue(peers, db, web):
    a, b = peers
    cid = new_customer(a)
    disabled, issued = race(
        lambda: a.post(f"{CUSTOMERS}/{cid}/disable", json={}),
        lambda: b.post(KEYS, json=payload(cid), headers=headers()),
    )
    assert disabled.status_code == 200 and issued.status_code in (200, 409)
    assert rows(db, Customer, id=UUID(cid))[0].status == "disabled"
    assert len(rows(db, ApiKey, customer_id=UUID(cid))) == int(issued.status_code == 200)
    if issued.status_code == 200:
        assert actions(db, issued.json()["id"]) == ["key.issue"]
        with web.client(issued.json()["plaintext"]) as client:
            assert client.get("/v1/models").status_code == 401
    assert b.post(KEYS, json=payload(cid), headers=headers()).status_code == 409
