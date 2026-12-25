"""D: existing gateway, real session policy, separate synthetic accounts and loopback only."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError

from app.db.models import LedgerEntry, TenantPrice, UsageRecord
from app.db.repo import Repository
from tests.conftest import _migrate, chat_body
from tests.exercise import Exercise
from tests.mt_seed import SELF
from tests.test_admin_operations import CHAT, KEYS, payload, rows
from tests.test_admission import wait_until
from tests.test_catalog import NEW, OLD, PATH
from tests.test_console import path, policy, post
from tests.test_mt_b import invite
from tests.test_mt_c import act, approve, bind, credentials, grant, identities, signed
from tests.test_web_auth import ORIGIN

MODEL = "shared-flash"
SALE = ["4", "0.08", "16"]


@pytest.fixture
def database_url(request, tmp_path_factory):
    # Dedicated SQLite copy per test: price history is append only, including DELETE.
    base = request.getfixturevalue("database_url")
    if base.startswith("postgresql"):
        return base
    url = f"sqlite+aiosqlite:///{tmp_path_factory.mktemp('directory')}/d_test.sqlite3"
    _migrate(url)
    return url


def publish(c, action, revision, model=MODEL, **extra):
    return post(
        c,
        PATH,
        dict(action=action, revision=revision, confirmed=True, reason="test", id=model, **extra),
    )


def setup(admin, sale, cid, cost=OLD):
    bind(admin)
    assert (
        publish(
            admin, "create", 1, name="demo", default_max_tokens=2048, sale=sale, cost=cost
        ).status_code
        == 200
    )
    assert publish(admin, "publish", 2).status_code == 200
    assert (
        policy(
            admin, str(cid), allowed_models=[MODEL], rpm_limit=100, max_keys=4, concurrency_limit=8
        ).status_code
        == 200
    )
    return issue(admin, cid)


def issue(admin, cid):
    result = post(
        admin, KEYS, payload(str(cid), allowed_models=[MODEL], rpm_limit=100, concurrency_limit=8)
    )
    assert result.status_code == 200, result.status_code
    return result.json()["plaintext"]


@pytest.fixture
def lab(db, monkeypatch, gateway_factory, tmp_path, fake_upstream, request):
    a, b, password = identities(db)
    grants = [grant(t) for t in (SELF, a, b)]
    for g in grants:
        assert approve(db, g, tmp_path) == 0
    monkeypatch.setenv("MT_B_TENANTS", json.dumps({str(t): [MODEL] for t in (a, b)}))

    async def old(repo, tid):
        changes = Repository(repo._sessions, management_owner=tid)
        cid = (await changes.create_customer("same")).id
        _, plain = await changes.issue_key(cid, "old", [MODEL], 5, 1)
        return cid, plain

    (a1, previous), (a2, _), (b1, _) = [db.run(lambda r, t=t: old(r, t)) for t in (a, a, b)]
    monkeypatch.delenv("MT_B_TENANTS")
    runtime = Exercise({a1: a, a2: a, b1: b}, tmp_path, uuid4())
    creds = credentials(grants)
    monkeypatch.setenv("MT_C_EXERCISE", "1")
    monkeypatch.setenv("MT_C_INFERENCE", json.dumps(creds))
    scenario = getattr(request, "param", "ok")
    gw = gateway_factory(
        app_env="test",
        web_origin=ORIGIN,
        exercise=runtime,
        model_config_source="database",
        model_fake_url=fake_upstream.url + f"/{scenario}/v1/chat/completions",
        queue_timeout_seconds=10,
    )
    with ExitStack() as stack:
        x, y = [signed(stack, gw, password, n) for n in ("alpha", "beta")]
        key_a = setup(x, NEW, a1)
        key_b = setup(y, SALE, b1, ["3", "0.05", "9"])
        yield gw, runtime, x, y, a1, a2, b1, key_a, key_b, previous, creds, stack, password


def test_two_prices(lab, db, fake_upstream):
    gw, rt, a, b, a1, a2, b1, ka, kb, old, creds, stack, password = lab
    with gw.client(old) as denied:
        assert denied.get("/v1/models").status_code == 401
    assert not fake_upstream.state.requests
    for i, (key, cid, charge) in enumerate([(ka, a1, 711), (kb, b1, 948)]):
        with gw.client(key) as api:
            assert [m["id"] for m in api.get("/v1/models").json()["data"]] == [MODEL]
            assert (
                api.post(
                    CHAT, json=chat_body(MODEL), headers={"X-Tenant-Id": str(rt.allowed[a2])}
                ).status_code
                == 200
            )
            for endpoint in ("balance", "topups"):
                assert api.get("/v1/" + endpoint).status_code in (401, 404, 405)
        if (
            fake_upstream.state.requests[i].headers["authorization"]
            != "Bearer " + creds[2 + 2 * i]["secret"]
        ):
            pytest.fail("misrouted", pytrace=False)
        result = gw.server.call(rt.account(rt.allowed[cid], cid))
        assert result["reserved"] == "0.000000" and result["items"][0]["charged_micro"] == charge
        assert result["balance"] == ["9.999289", "9.999052"][i]
        assert db.balance(cid).balance_micro == 0 and not rows(db, LedgerEntry, customer_id=cid)
    assert gw.server.call(rt.account(rt.allowed[a2], a2))["balance"] == "10.000000"
    assert not rows(db, UsageRecord)
    assert publish(b, "prices", 3, sale=SALE, cost=OLD).status_code == 200
    # Repricing only changes future snapshots. Verify the common-cost reference case.
    with gw.client(kb) as api:
        assert api.post(CHAT, json=chat_body(MODEL)).status_code == 200
    from sqlalchemy import select

    from tests.exercise import entries

    async def amounts():
        async with rt.sessions() as session:
            return (
                await session.execute(
                    select(entries.c.amount, entries.c.usage)
                    .where(entries.c.amount < 0)
                    .order_by(entries.c.created)
                )
            ).all()

    assert [(v, u["cost_amount"]) for v, u in gw.server.call(amounts())] == [
        (-711, "0.00047400"),
        (-948, "0.00056100"),
        (-948, "0.00047400"),
    ]
    assert publish(a, "prices", 3, sale=SALE, cost=OLD).status_code == 200
    external = b.get(PATH).json()["models"][0]["history"][0]["id"]
    assert publish(a, "restore", 4, version_id=external).status_code == 404
    assert publish(a, "prices", 3, sale=SALE, cost=OLD).status_code == 409
    assert publish(a, "prices", 4, sale=["1", "0.01", "1"], cost=OLD).status_code == 400
    own = next(
        v["id"]
        for v in a.get(PATH).json()["models"][0]["history"]
        if v["kind"] == "sale" and v["version"] == 1
    )
    assert publish(a, "restore", 4, version_id=own).status_code == 200
    assert a.get(PATH).json()["models"][0]["sale"] == ["3.00", "0.06", "12.00"]
    for name in ("ops", "fin", "platform"):
        c = signed(stack, gw, password, name)
        assert publish(c, "unpublish", 5).status_code == 403
        response = c.get(PATH)
        if name == "platform":
            assert response.status_code == 403
        else:
            assert response.status_code == 200 and ("cost" in response.text) == (name == "fin")
            assert "operator" not in response.text and "subject" not in response.text
    member = invite(stack, gw, a, "alpha-member", str(a1))
    account = member.get("/api/console/exercise-account")
    assert (
        account.status_code == 200 and "cost" not in account.text and "upstream" not in account.text
    )
    assert member.get("/api/console/balance").status_code == 403
    assert member.get("/api/console/models").json()["items"][0]["sale"] == ["3.00", "0.06", "12.00"]
    assert policy(b, str(a1)).status_code == 404
    assert a.get(path(b1)).status_code == 404

    async def bad(repo):
        async with repo._sessions.begin() as session:
            await session.execute(
                update(TenantPrice).where(TenantPrice.id == UUID(own)).values(input=123)
            )

    with pytest.raises(DBAPIError):
        db.run(bad)


@pytest.mark.parametrize("lab", ["catalog_hold"], indirect=True)
@pytest.mark.parametrize("change", ["prices", "rotate", "pause", "republish", "disable", "revoke"])
def test_waiters(lab, change, fake_upstream):
    gw, rt, a, b, cid, _, _, key, *_ = lab
    state = fake_upstream.state
    assert act(a, "capacity", 4, 1).status_code == 200
    pool_key = next(iter(gw.proxy.gate._gates))
    with gw.client(key, timeout=25) as api, ThreadPoolExecutor(2) as pool:

        def call():
            return api.post(CHAT, json=chat_body(MODEL)).status_code

        try:
            first = pool.submit(call)
            wait_until(lambda: len(state.requests) == 1)
            queued = pool.submit(call)
            wait_until(lambda: gw.proxy.gate.stats(pool_key).waiting == 1)
            if change == "prices":
                assert publish(a, "prices", 3, sale=SALE, cost=OLD).status_code == 200
            elif change == "rotate":
                assert act(a, "rotate", 5, 2).status_code == 200
            elif change == "republish":
                assert publish(a, "unpublish", 3).status_code == 200
                assert publish(a, "publish", 4).status_code == 200
            elif change == "pause":
                assert act(a, "disable", 5).status_code == 200
                assert act(a, "enable", 6).status_code == 200
            elif change == "disable":
                for op in ("disable", "enable"):
                    assert a.post(f"/api/admin/customers/{cid}/{op}", json={}).status_code == 200
            else:
                kid = next(k["id"] for k in a.get(KEYS).json()["items"] if k["name"] != "old")
                assert a.post(f"{KEYS}/{kid}/revoke", json={}).status_code == 200
        finally:
            state.hold.release(3)
        assert first.result() == 200
        assert queued.result() in ([200] if change == "prices" else [401, 503])
        if change == "prices":
            assert call() == 200
    result = gw.server.call(rt.account(rt.allowed[cid], cid))
    assert sorted(i["charged_micro"] for i in result["items"]) == (
        [711, 711, 948] if change == "prices" else [0, 711]
    )
    assert result["reserved"] == "0.000000"
    assert len(state.requests) == (3 if change == "prices" else 1)
    assert gw.proxy.gate.stats(pool_key).in_use == 0


@pytest.mark.parametrize(
    ("lab", "charge"),
    [("captured_stream_a", 711), ("captured_stream_d", 723), ("abort_stream", 0)],
    indirect=["lab"],
)
def test_stream(lab, charge):
    gw, rt, _, _, cid, _, _, key, *_ = lab
    with gw.client(key) as api:
        result = api.post(CHAT, json=chat_body(MODEL, stream=True))
        assert result.status_code == 200
        assert "deepseek-v4.1-flash-1017" not in result.text

    def settled():
        return gw.server.call(rt.account(rt.allowed[cid], cid))

    wait_until(lambda: bool(settled()["items"]))
    assert settled()["items"][0]["charged_micro"] == charge and settled()["reserved"] == "0.000000"


def test_recovery(lab, db, monkeypatch, fake_upstream):
    from sqlalchemy import select

    from app.core.journal import SettlementJournal
    from tests.exercise import entries

    gw, rt, a, _, cid, _, other, key, *_ = lab

    async def fail(*args):
        raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(rt, "settle", fail)
        with gw.client(key) as api:
            assert api.post(CHAT, json=chat_body(MODEL)).status_code == 200
        gw.server.call(rt.settler.aclose())
    pending, damaged = rt.settler._journal.load()
    assert len(pending) == 1 and not damaged
    record = next(iter(pending.values()))
    rid = record.usage.request_id
    assert not gw.server.call(rt.recovery_owner(rid, other, record.usage.key_id))
    assert publish(a, "prices", 3, sale=SALE, cost=OLD).status_code == 200
    assert act(a, "disable", 4).status_code == 200
    gw.server.call(rt.settler.recover())
    assert rt.settler._journal.load() == ({}, [])
    rt.settler._journal.append(record)
    gw.server.call(rt.settler.recover())
    assert len(fake_upstream.state.requests) == 1
    assert gw.server.call(rt.account(rt.allowed[cid], cid))["balance"] == "9.999289"
    assert gw.server.call(rt.account(rt.allowed[other], other))["balance"] == "10.000000"
    assert not db.records() and not db.ledger(cid)
    assert SettlementJournal(gw.settings.settlement_journal_path).load() == ({}, [])

    async def verify():
        async with rt.sessions() as session:
            row = (await session.execute(select(entries).where(entries.c.request_id == rid))).one()
            assert row.amount == -711 and row.usage["cost_amount"] == "0.00047400"
        async with rt.sessions.begin() as session:
            await session.execute(update(entries).values(amount=0))

    with pytest.raises(DBAPIError):
        gw.server.call(verify())


def test_insufficient_and_races(lab, fake_upstream):
    gw, rt, a, _, cid, _, _, key, *_ = lab

    def change(value):
        return publish(a, "prices", 3, sale=["3", "0.06", value], cost=OLD).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(change, ["500000", "600000"])) == [200, 409]
    with gw.client(key) as api:
        assert api.post(CHAT, json=chat_body(MODEL, max_tokens=100)).status_code == 402
    assert not fake_upstream.state.requests
    assert gw.server.call(rt.account(rt.allowed[cid], cid))["reserved"] == "0.000000"


def test_key_and_price_constraints(lab, db):
    from app.db.models import ApiKey, ExerciseKey, TenantModel

    gw, rt, a, b, cid, _, other, *_ = lab
    foreign = rt.allowed[other]
    model = rows(db, TenantModel, tenant_id=rt.allowed[cid])[0]
    key = rows(db, ApiKey, customer_id=cid, name="old")[0]

    async def cross(repo, row):
        async with repo._sessions.begin() as session:
            session.add(row)

    for row in [
        ExerciseKey(tenant_id=foreign, customer_id=other, key_id=key.id),
        TenantPrice(
            id=uuid4(),
            tenant_id=foreign,
            model_id=model.id,
            kind="sale",
            version=20,
            input=3,
            output=12,
            cached=1,
            reason="test",
            operator="test",
        ),
    ]:
        with pytest.raises(DBAPIError):
            db.run(lambda repo, row=row: cross(repo, row))
    assert (
        publish(
            a, "create", 3, MODEL.upper(), name="same", default_max_tokens=2048, sale=NEW, cost=OLD
        ).status_code
        == 409
    )
    assert (
        publish(
            a, "create", 3, "alias", name="alias", default_max_tokens=2048, sale=NEW, cost=OLD
        ).status_code
        == 200
    )
    assert publish(a, "publish", 4, "alias").status_code == 200
    assert b.get(PATH).json()["revision"] == 3
    from app.core.directory import routes

    async def load():
        async with rt.primary() as session:
            return await routes(session, rt.allowed[cid])

    models = gw.server.call(load())
    assert len(models) == 2 and models[0].gate_key == models[1].gate_key


@pytest.mark.parametrize("lab", ["cache_e2"], indirect=True)
def test_cache_charge(lab):
    gw, rt, _, _, cid, _, _, key, *_ = lab
    with gw.client(key) as api:
        assert api.post(CHAT, json=chat_body(MODEL)).status_code == 200
    # 38 * 3 + 1792 * .06 + 30 * 12 = 581.52 micro, round once.
    result = gw.server.call(rt.account(rt.allowed[cid], cid))
    assert result["items"][0]["charged_micro"] == 582 and result["balance"] == "9.999418"


def test_atomic_reservation(lab):
    import asyncio

    from app.core.directory import hold_snapshot, lookup, routes
    from app.core.keys import hash_key

    gw, rt, _, _, cid, _, other, key, *_ = lab

    async def run():
        async with rt.primary() as session:
            principal = await lookup(session, hash_key(key))
            route = (await routes(session, principal.tenant_id))[0]
            snap = hold_snapshot(principal, route)
        with pytest.raises(ValueError):
            await rt.hold("foreign", other, 1, snapshot=snap)
        return await asyncio.gather(
            *(rt.hold(str(uuid4()), cid, 6000000, snapshot=snap) for _ in range(3))
        )

    results = gw.server.call(run())
    assert sum(h.ok for h in results) == 1
    assert gw.server.call(rt.account(rt.allowed[cid], cid))["available"] == "4.000000"
    assert gw.server.call(rt.account(rt.allowed[other], other))["available"] == "10.000000"
