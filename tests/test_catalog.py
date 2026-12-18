"""8C: real database, loopback fake upstream, web sessions and customer API."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, update
from sqlalchemy.exc import DBAPIError

from app.core.catalog import FLASH, import_models
from app.core.reconciliation import _check_pair
from app.db.models import AuditEvent, ModelChannel, PriceVersion
from tests.conftest import chat_body
from tests.test_admin_operations import CHAT, headers, login, rows, wait_until
from tests.test_web_auth import ORIGIN, seed

PATH = "/api/admin/catalog"
GATE = "default:" + FLASH
NEW = ["3", "0.06", "12"]
OLD = ["2", "0.04", "8"]


@pytest.fixture
def setup_catalog(gateway_factory, fake_upstream, tmp_path, db):
    url = fake_upstream.url + "/catalog_hold/v1/chat/completions"
    gw = gateway_factory(
        app_env="test",
        web_origin=ORIGIN,
        model_config_source="database",
        model_fake_url=url,
        gate_default_concurrency=2,
        queue_timeout_seconds=10,
    )
    file = tmp_path / "models.yaml"
    data = dict(
        id="flash",
        upstream_model=FLASH,
        upstream_url=url,
        price_input="2",
        price_cached="0.04",
        price_output="8",
        cost_input="2",
        cost_cached="0.04",
        cost_output="8",
    )
    file.write_text(json.dumps({"models": [data, dict(data, id=FLASH)]}))

    def load(apply=True, revision=None):
        async def run(repo):
            async with repo._sessions.begin() as session:
                await import_models(
                    session,
                    gw.settings,
                    SimpleNamespace(
                        file=file,
                        apply=apply,
                        operator="tester",
                        reason="初始化",
                        revision=revision,
                    ),
                )

        db.run(run)

    return gw, load, file


@pytest.fixture
def catalog(setup_catalog, db):
    gw, load, _ = setup_catalog
    load()
    with httpx.Client(base_url=gw.url) as client:
        login(client, seed(db, "super_admin")[0])
        yield gw, client


def change(client, action, revision=1, token=None, **fields):
    return client.post(
        PATH,
        headers=token or headers(),
        json=dict(action=action, revision=revision, reason="测试发布", confirmed=True, **fields),
    )


def test_import(setup_catalog, db):
    gw, load, file = setup_catalog
    load(False)
    assert not rows(db, ModelChannel)
    with gw.client() as client:
        assert client.get("/v1/models").status_code == 503
        assert client.post(CHAT, json=chat_body()).status_code == 503
    load()
    load()
    assert len(rows(db, PriceVersion)) == 4
    assert len(rows(db, AuditEvent, action="models.import")) == 1
    data = json.loads(file.read_text())
    data["models"][0]["price_input"] = "3"
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load()
    load(revision=1)
    assert len(rows(db, PriceVersion)) == 5
    data["models"][1]["price_output"] = "0"
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load(revision=2)
    assert rows(db, ModelChannel)[0].revision == 2


def test_inflight(catalog, db, fake_upstream):
    gw, admin = catalog
    state = fake_upstream.state
    with gw.client(timeout=25) as api, ThreadPoolExecutor(3) as pool:

        def call(model, stream=False):
            return api.post(CHAT, json=chat_body(model, stream=stream))

        try:
            calls = [pool.submit(call, "flash", True), pool.submit(call, "flash")]
            wait_until(lambda: len(state.requests) == 2)
            calls.append(pool.submit(call, "flash"))
            wait_until(lambda: gw.proxy.gate.stats(GATE).waiting == 1)
            before = admin.get(PATH).json()
            assert before["revision"] == 1
            token = headers()

            def publish():
                return change(admin, "prices", token=token, id="flash", sale=NEW, cost=OLD)

            assert publish().json() == {"replayed": False}
            assert publish().json() == {"replayed": True}
            assert change(admin, "disable", token=token).status_code == 409
            assert change(admin, "disable").status_code == 409
        finally:
            state.hold.release(4)
        for f in calls:
            assert f.result().status_code == 200
        old = db.wait_records(3)
        assert len(old) == 3
        assert call("flash").status_code == 200
        records = db.wait_records(4)
        assert sorted(r.amount for r in records) == [Decimal("0.000474")] * 3 + [
            Decimal("0.000711")
        ]
        assert {r.cost_amount for r in records} == {Decimal("0.000474")}
        assert len({r.sale_version_id for r in old}) == 1
        assert len({r.sale_version_id for r in records}) == 2
        assert {r.config_revision for r in old} == {1}
        assert len({r.cost_version_id for r in records}) == 1
        assert {r.sent_model for r in records} == {FLASH}
        assert all(r.model == "flash" and r.channel_id == "moma" for r in records)
        assert sorted(
            e.amount_micro for e in db.ledger(gw.key.customer_id) if e.amount_micro < 0
        ) == [-711, -474, -474, -474]
        detail = SimpleNamespace(
            inference_name=FLASH,
            think_tokens=0,
            status_code="200",
            call_result=None,
            prompt_tokens=37,
            cached_tokens=0,
            completion_tokens=50,
        )
        assert _check_pair(old[0], detail) is None
        version = next(v["id"] for v in before["models"][-1]["history"] if v["kind"] == "sale")
        assert change(admin, "restore", 2, id="flash", version_id=version).status_code == 200
        assert len(rows(db, PriceVersion)) == 6


@pytest.mark.parametrize("action,status", [("disable", 503), ("unpublish", 404)])
def test_stop_queued(catalog, db, fake_upstream, action, status):
    gw, admin = catalog
    assert change(admin, "capacity", capacity=1).status_code == 200
    with gw.client(timeout=25) as api, ThreadPoolExecutor(2) as pool:
        try:
            first = pool.submit(api.post, CHAT, json=chat_body())
            wait_until(lambda: len(fake_upstream.state.requests) == 1)
            second = pool.submit(api.post, CHAT, json=chat_body("flash"))
            wait_until(lambda: gw.proxy.gate.stats(GATE).waiting == 1)
            assert (
                change(
                    admin, action, 2, **({"id": "flash"} if action == "unpublish" else {})
                ).status_code
                == 200
            )
        finally:
            fake_upstream.state.hold.release(2)
        assert first.result().status_code == 200
        assert second.result().status_code == status
        assert len(fake_upstream.state.requests) == 1
        assert sorted(r.amount for r in db.wait_records(2)) == [0, Decimal("0.000474")]
        assert gw.proxy.gate.stats(GATE).in_use == 0
        assert api.post(CHAT, json=chat_body("flash")).status_code == status
        assert db.balance(gw.key.customer_id).reserved_micro == 0


@pytest.mark.parametrize("role", ["finance", "operator", "customer"])
def test_roles(setup_catalog, role, db):
    gw, load, _ = setup_catalog
    load()
    with httpx.Client(base_url=gw.url) as client:
        login(client, seed(db, role)[0])
        result = client.get(PATH)
        assert change(client, "disable").status_code == 403
        if role == "customer":
            assert result.status_code == 403
        else:
            assert not result.json()["writable"]
            assert ("cost" in result.text) == (role == "finance")
            assert "account" not in result.text and "explicit_keys" not in result.text


def test_prices_and_conflicts(catalog, db):
    _, client = catalog
    for price in ["0", "1", "2.001", "NaN", "1000000", "-1", 3]:
        assert change(
            client, "prices", id=FLASH, sale=[price, "0.04", "8"], cost=OLD
        ).status_code in (400, 422)
    assert change(client, "capacity", capacity=33).status_code in (400, 422)
    assert (
        change(
            client, "create", id="FLASH", name="重复", default_max_tokens=5, sale=OLD, cost=OLD
        ).status_code
        == 409
    )
    assert len(rows(db, PriceVersion)) == 4
    if not db.url.startswith("postgresql"):
        return
    token = headers()
    with ThreadPoolExecutor(2) as pool:
        responses = list(
            pool.map(
                lambda _: change(client, "prices", id=FLASH, sale=NEW, cost=OLD, token=token),
                range(2),
            )
        )
        assert sorted(r.json()["replayed"] for r in responses) == [False, True]
        responses = list(pool.map(lambda n: change(client, "capacity", 2, capacity=n), [1, 3]))
        assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(rows(db, PriceVersion)) == 5
    for stmt in (update(PriceVersion).values(reason="改写"), delete(PriceVersion)):

        async def run(repo, statement=stmt):
            async with repo._sessions.begin() as session:
                await session.execute(statement)

        with pytest.raises(DBAPIError):
            db.run(run)


def test_resize_fifo_and_revision(catalog, fake_upstream):
    gw, admin = catalog
    state = fake_upstream.state
    with gw.client(timeout=25) as api, ThreadPoolExecutor(4) as pool:

        def send(n):
            return pool.submit(api.post, CHAT, json=chat_body("flash", max_tokens=n))

        try:
            assert change(admin, "capacity", capacity=1).status_code == 200
            calls = [send(1)]
            wait_until(lambda: len(state.requests) == 1)
            for i in [2, 3]:
                calls.append(send(i))
                wait_until(lambda n=i: gw.proxy.gate.stats(GATE).waiting == n - 1)
            assert change(admin, "capacity", 2, capacity=2).status_code == 200
            wait_until(lambda: len(state.requests) == 2)
            assert change(admin, "capacity", 3, capacity=1).status_code == 200
            gw.proxy.gate.configure(GATE, 32, 2)
            calls.append(send(4))
            wait_until(lambda: gw.proxy.gate.stats(GATE).waiting == 2)
            state.hold.release()
            wait_until(lambda: gw.proxy.gate.stats(GATE).in_use == 1)
            assert len(state.requests) == 2 and gw.proxy.gate.stats(GATE).capacity == 1
        finally:
            state.hold.release(4)
        assert all(f.result().status_code == 200 for f in calls)
        assert [json.loads(r.body)["max_tokens"] for r in state.requests] == [1, 2, 3, 4]


def test_audit_failure_and_new_model(catalog, db):
    from sqlalchemy import event

    gw, admin = catalog

    def fail(*_):
        raise RuntimeError("audit failure")

    token = headers()

    def create():
        return change(
            admin,
            "create",
            token=token,
            id="new",
            name="新增",
            default_max_tokens=512,
            sale=OLD,
            cost=OLD,
        )

    event.listen(AuditEvent, "before_insert", fail)
    try:
        assert create().status_code == 500
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert len(rows(db, PriceVersion)) == 4
    assert create().status_code == 200
    with gw.client() as api:

        def ids():
            return {m["id"] for m in api.get("/v1/models").json()["data"]}

        assert "new" not in ids()
        assert change(admin, "publish", 2, id="new").status_code == 200
        assert "new" in ids()
        assert change(admin, "unpublish", 3, id="new").status_code == 200
        assert "new" not in ids()
        assert change(admin, "disable", 4).status_code == 200
        assert not ids()
        assert change(admin, "enable", 5).status_code == 200
        assert ids() == {"flash", FLASH}


def test_recover_across_publication(catalog, db, tmp_path):
    from unittest.mock import Mock, patch

    from app.core.journal import SettlementJournal
    from tests.test_journal import _pending, _settler

    _, admin = catalog
    item = _pending(db)
    versions = rows(db, PriceVersion)
    sale = next(v for v in versions if v.kind == "sale")
    cost = next(v for v in versions if v.kind == "cost" and v.model_id == sale.model_id)
    item.usage.sale_version_id = sale.id
    item.usage.cost_version_id = cost.id
    item.usage.channel_id = "moma"
    item.usage.config_revision = 1
    item.usage.sent_model = FLASH
    item.usage.cost_input = Decimal(2)
    item.usage.cost_cached = Decimal("0.04")
    item.usage.cost_output = Decimal(8)
    item.usage.cost_amount = item.usage.amount
    from app.db.models import GatewayModel

    item.usage.model = rows(db, GatewayModel, id=sale.model_id)[0].public_id
    path = tmp_path / "journal"

    async def fail(repo):
        settler = _settler(repo, path, Mock())
        with patch.object(repo, "settle", side_effect=ConnectionError):
            assert (
                await settler.settle(
                    item.usage.request_id, item.usage.customer_id, 474, item.usage.model_dump()
                )
                is None
            )
        await settler.aclose()

    db.balances(fail)
    assert change(admin, "prices", id=item.usage.model, sale=NEW, cost=OLD).status_code == 200

    async def recover(repo):
        for _ in range(2):
            settler = _settler(repo, path, Mock())
            await settler.recover()
            await settler.aclose()

    db.balances(recover)
    assert SettlementJournal(path).load() == ({}, [])
    (row,) = db.records()
    assert row.sale_version_id == sale.id and row.cost_version_id == cost.id
    assert (
        row.sent_model == FLASH and row.config_revision == 1 and row.amount == Decimal("0.000474")
    )
    assert [e.amount_micro for e in db.ledger(item.usage.customer_id) if e.amount_micro < 0] == [
        -474
    ]
