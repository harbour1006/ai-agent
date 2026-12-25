"""Procurement gate: no customer-facing call capability is enabled here."""

import asyncio
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.core import audit
from app.core.catalog import FLASH
from app.core.errors import GatewayError
from app.core.gate import GateTimeout, InMemoryConcurrencyGate
from app.core.passwords import hash_password
from app.core.procurement import Registration, Resolver
from app.db.models import CredentialRef, PurchaseBinding, PurchasePermit, Tenant, User, utcnow
from scripts.gwctl import main_async
from scripts.mt_preflight import replica, source_id
from tests.conftest import chat_body
from tests.mt_seed import SELF
from tests.test_tenants import LOGIN, client
from tests.test_web_auth import ORIGIN

PATH = "/api/admin/procurement"


def grant(tid):
    return Registration(
        tenant_id=tid,
        subject=uuid4(),
        slots=[uuid4(), uuid4()],
        alias="local",
        ceiling=10,
        purpose="inference",
        endpoint="local-fake",
        model=FLASH,
    )


def credentials(grants):
    return [
        dict(
            tenant=str(g.tenant_id),
            subject=str(g.subject),
            slot=str(slot),
            version=i,
            purpose=g.purpose,
            secret=secrets.token_hex(24),
        )
        for g in grants
        for i, slot in enumerate(g.slots, 1)
    ]


def identities(db):
    password = secrets.token_urlsafe(20)
    a, b = uuid4(), uuid4()

    async def setup(repo):
        encoded = await hash_password(password)
        async with repo._sessions.begin() as session:
            for name, tid, role in [
                ("alpha", a, "super_admin"),
                ("beta", b, "super_admin"),
                ("platform", None, "platform_admin"),
                ("ops", a, "operator"),
                ("fin", a, "finance"),
                ("self", SELF, "super_admin"),
            ]:
                uid = uuid4()
                if name in ("alpha", "beta"):
                    session.add(
                        Tenant(
                            id=tid,
                            code=name,
                            name=name,
                            first_admin_id=uid,
                            onboarded=True,
                            status="active",
                        )
                    )
                    await session.flush()
                session.add(
                    User(
                        id=uid,
                        tenant_id=tid,
                        role=role,
                        status="active",
                        username=name,
                        username_normalized=name,
                        email=name + "@example.org",
                        email_normalized=name + "@example.org",
                        display_name=name,
                        password_hash=encoded,
                    )
                )

    db.run(setup)
    return a, b, password


def signed(stack, gw, password, name):
    c = stack.enter_context(client(gw))
    assert c.post(LOGIN, json=dict(login=name, password=password)).status_code == 200
    return c


def act(c, action, revision, value=None, path=PATH, token=None):
    data = dict(action=action, revision=revision, reason="演练", confirmed=True)
    if value is not None:
        data["value"] = value
    return c.post(path, json=data, headers={"Idempotency-Key": token or str(uuid4())})


def bind(c):
    assert act(c, "bind", 1, 1).status_code == 200
    assert act(c, "subscribe", 2).status_code == 200
    assert act(c, "enable", 3).status_code == 200
    assert c.get(PATH).json()["ready"]


def approve(db, g, tmp_path, **changes):
    now = utcnow()
    body = (
        dict(
            source=source_id(replica(db.url, "test")),
            version="mt-c-1",
            approved_by="fixture",
            approved_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=10)).isoformat(),
            evidence="synthetic",
            grant=g.model_dump(mode="json"),
        )
        | changes
    )
    raw = json.dumps(body).encode()
    file = tmp_path / str(uuid4())
    file.write_bytes(raw)
    args = [
        "mt-c-register",
        "--manifest",
        str(file),
        "--approved-digest",
        hashlib.sha256(raw).hexdigest(),
        "--operator",
        "tester",
        "--apply",
    ]
    result = asyncio.run(main_async(args, db.url))
    if result == 0:
        assert asyncio.run(main_async(args, db.url)) == 0
    return result


@pytest.fixture
def purchase(db, monkeypatch, tmp_path, gateway_factory, fake_upstream):
    a, b, password = identities(db)
    ga, gb = grant(a), grant(b)
    assert approve(db, ga, tmp_path, source="other") == 1
    legacy = grant(SELF)
    assert approve(db, legacy, tmp_path) == 0
    assert approve(db, ga.model_copy(update=dict(subject=legacy.subject)), tmp_path) == 1
    assert approve(db, ga, tmp_path) == 0
    for attr in [
        dict(subject=ga.subject),
        dict(slots=ga.slots),
        dict(purpose="usage"),
        dict(endpoint="standard"),
        dict(model="other"),
    ]:
        assert approve(db, gb.model_copy(update=attr), tmp_path) == 1
    assert approve(db, gb, tmp_path) == 0
    creds = credentials([ga, gb])
    monkeypatch.setenv("MT_C_EXERCISE", "1")
    monkeypatch.setenv("MT_C_INFERENCE", json.dumps(creds))
    gw = gateway_factory(
        app_env="test",
        model_config_source="database",
        web_origin=ORIGIN,
        model_fake_url=fake_upstream.url + "/ok/v1/chat/completions",
    )
    with ExitStack() as stack:
        users = [
            signed(stack, gw, password, n)
            for n in ["alpha", "beta", "platform", "ops", "fin", "self"]
        ]
        yield gw, users, ga, gb, creds


def test_control_and_isolation(purchase, db, monkeypatch, fake_upstream):
    gw, (a, b, root, ops, fin, s), ga, gb, creds = purchase
    url = f"/api/platform/tenants/{ga.tenant_id}/procurement"
    assert set(root.get(url).json()) == {"revision", "enabled", "ceiling", "approved"}
    for c in [root, ops, fin]:
        assert c.get(PATH).status_code == act(c, "bind", 1, 1).status_code == 403
    assert a.get(url).status_code == 403
    assert not s.get(PATH).json()["approved"]
    assert a.get(PATH, params={"tenant_id": str(gb.tenant_id)}).status_code == 400
    assert act(a, "bind", 1, 9).status_code == 404
    assert act(a, "pause", 1).status_code == 403
    assert act(root, "bind", 1, 1, url).status_code == 403
    service = gw.server.app.state.procurement

    async def probe(repo, g):
        async with repo._sessions() as session:
            p, r = await service.resolve(session, g.tenant_id)
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as adapter:
                result = await adapter.post(
                    service.url,
                    json=chat_body(),
                    headers={
                        "Authorization": "Bearer " + service.credential(p, r).get_secret_value()
                    },
                )
                assert result.status_code == 200
            return service.pool(p)

    with pytest.raises(GatewayError):
        db.run(lambda repo: probe(repo, ga))
    assert not fake_upstream.state.requests
    bind(a)
    bind(b)
    pools = [db.run(lambda repo, g=g: probe(repo, g)) for g in (ga, gb)]
    assert pools[0] != pools[1]
    assert act(a, "capacity", 4, 11).status_code == 409
    token = str(uuid4())
    assert act(a, "rotate", 4, 2, token=token).status_code == 200
    assert act(a, "rotate", 4, 2, token=token).json()["replayed"]
    assert act(a, "rotate", 5, 1).status_code == 409
    assert db.run(lambda repo: probe(repo, ga)) == pools[0]
    for request, i in zip(fake_upstream.state.requests, [0, 2, 1], strict=True):
        if request.headers.get("authorization") != "Bearer " + creds[i]["secret"]:
            pytest.fail("wrong adapter credential", pytrace=False)
    assert act(root, "ceiling", 5, 2, url).status_code == 200
    assert gw.proxy.gate.stats(pools[0]).capacity == 2
    assert act(root, "pause", 6, path=url).status_code == 200
    assert not a.get(PATH).json()["ready"] and b.get(PATH).json()["ready"]
    with pytest.raises(GatewayError):
        db.run(lambda repo: probe(repo, ga))
    assert act(root, "resume", 7, path=url).status_code == 200

    def fail(*args, **kwargs):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(audit, "record_audit", fail)
        assert act(a, "disable", 8).status_code == 503
    assert a.get(PATH).json()["ready"]
    assert act(a, "unsubscribe", 8).status_code == 200
    assert a.get("/api/admin/catalog").status_code == 403
    text = a.get(PATH).text + root.get(url).text
    assert str(ga.subject) not in text and str(ga.slots[0]) not in text
    if any(row["secret"] in db.dump_text() + text for row in creds):
        pytest.fail("credential disclosure", pytrace=False)

    async def sql(repo, stmt):
        async with repo._sessions.begin() as session:
            await session.execute(stmt)

    for stmt in (
        update(CredentialRef).where(CredentialRef.tenant_id == ga.tenant_id).values(slot=uuid4()),
        update(PurchaseBinding).where(PurchaseBinding.tenant_id == ga.tenant_id).values(version=6),
        update(PurchasePermit)
        .where(PurchasePermit.tenant_id == ga.tenant_id)
        .values(subject=uuid4(), revision=10),
    ):
        with pytest.raises(IntegrityError):
            db.run(lambda repo, stmt=stmt: sql(repo, stmt))


def test_missing_and_invalid(purchase, monkeypatch, fake_upstream):
    gw, _, g, _, creds = purchase
    for url in [
        "http://example.invalid/ok/v1/chat/completions",
        "http://127.0.0.1:99/ok/v1/chat/completions?target=x",
        None,
    ]:
        with pytest.raises(ValueError):
            Resolver.load(gw.settings.model_copy(update={"model_fake_url": url}))
    for rows in [
        [creds[0] | dict(purpose="usage")],
        [creds[0], creds[0]],
        [creds[0], creds[1] | dict(secret=creds[0]["secret"])],
    ]:
        monkeypatch.setenv("MT_C_INFERENCE", json.dumps(rows))
        with pytest.raises(ValueError):
            Resolver.load(gw.settings)
    monkeypatch.delenv("MT_C_INFERENCE")
    assert (
        Resolver.load(gw.settings).credential(
            g, CredentialRef(tenant_id=g.tenant_id, version=1, slot=g.slots[0])
        )
        is None
    )
    assert not fake_upstream.state.requests


def test_concurrent_binding(purchase, db):
    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL binding lock")
    _, (a, *_), *_ = purchase
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda v: act(a, "bind", 1, v).status_code, [1, 2]))
    assert sorted(responses) == [200, 409]


async def test_physical_pools():
    gate = InMemoryConcurrencyGate()
    a = PurchasePermit(subject=uuid4(), alias="flash")
    b = PurchasePermit(subject=uuid4(), alias="flash")
    key = Resolver.pool(a)
    gate.configure(key, 2, 1)
    first = await gate.acquire(key, 2, "one", 0.1)
    a.alias = "other"
    second = await gate.acquire(Resolver.pool(a), 40, "two", 0.1)
    independent = await gate.acquire(Resolver.pool(b), 1, "three", 0.1)
    gate.configure(key, 1, 2)
    gate.configure(key, 40, 1)
    first.release()
    with pytest.raises(GateTimeout):
        await gate.acquire(key, 40, "three", 0.01)
    second.release()
    independent.release()
    assert (
        gate.stats(key).capacity == 1
        and gate.stats(key).in_use == gate.stats(Resolver.pool(b)).in_use == 0
    )
