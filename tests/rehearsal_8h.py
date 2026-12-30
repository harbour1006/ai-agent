"""Explicit local PostgreSQL drill; not part of default pytest discovery.

Use a disposable cluster and h8_rehearsal_test only. The source is rebuilt by
conftest. The random restore database stays in this cluster until drill cleanup.
"""

import json
import os
import shutil
import subprocess
from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import make_url

from app.core import directory
from app.core.journal import SettlementJournal
from app.core.keys import hash_key
from app.core.operating import Operating
from app.main import create_app
from tests.conftest import ALL_TABLES, Db, chat_body
from tests.test_console import post
from tests.test_mt_d import CHAT, MODEL
from tests.test_mt_e import ef as ef
from tests.test_mt_e import order, pay


@pytest.fixture(scope="session", autouse=True)
def dedicated_cluster():
    url = make_url(os.environ["TEST_DATABASE_URL"])
    if (
        url.host != "127.0.0.1"
        or not url.port
        or url.query
        or url.password
        or url.database != "h8_rehearsal_test"
        or not url.username
    ):
        pytest.fail("dedicated local rehearsal cluster required")
    return url


@pytest.fixture(scope="session")
def database_url(dedicated_cluster, request):
    # Require the dedicated target before conftest can recreate a database.
    return request.getfixturevalue("database_url")


def snapshot(db):
    from sqlalchemy import text

    async def inspect(repo):
        async with repo._sessions.begin() as s:
            await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            assert await s.scalar(text("SELECT version_num FROM alembic_version")) == "0015"
            tables = set(
                await s.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))
            )
            assert tables == set(ALL_TABLES) | {"alembic_version"}
            data = {}
            for name in ALL_TABLES:
                # Compare all columns without printing records, including login/token hashes.
                data[name] = tuple(
                    (
                        await s.execute(
                            text(f"""
                    SELECT count(*), sha256(convert_to(string_agg(r, '' ORDER BY r), 'UTF8'))
                    FROM (SELECT to_jsonb(t)::text r FROM {name} t) q""")
                        )
                    ).one()
                )
            triggers = (
                await s.execute(
                    text("""SELECT c.relname,t.tgenabled::text,pg_get_triggerdef(t.oid)
                FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                WHERE NOT t.tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY 1,3""")
                )
            ).all()
            assert {
                "ledger_entries",
                "payment_callbacks",
                "audit_events",
                "model_price_versions",
            } <= {
                name for name, enabled, ddl in triggers if enabled == "O" and "append_only" in ddl
            }
            assert not await s.scalar(
                text("""SELECT count(*) FROM customers c
                LEFT JOIN customer_balances b ON b.customer_id=c.id
                WHERE b.customer_id IS NULL OR b.balance_micro != COALESCE((SELECT sum(amount_micro)
                FROM ledger_entries WHERE customer_id=c.id),0) OR b.reserved_micro != COALESCE(
                (SELECT sum(amount_micro) FROM balance_holds WHERE customer_id=c.id
                AND status='held'),0)""")
            )
            return data, triggers

    return db.run(inspect)


def test_backup_restore(dedicated_cluster, ef, db, fake_upstream, tmp_path, monkeypatch):
    exercise_restore(dedicated_cluster, ef, db, fake_upstream, tmp_path, monkeypatch)


def exercise_restore(dedicated_cluster, ef, db, fake_upstream, tmp_path, monkeypatch, bundle=None):
    url = dedicated_cluster
    assert db.url == str(url)
    gw, rt, a, b, _, _, u, _, w, z, cid, second, other, ka, kb, _ = ef
    for member in (u, z):
        pay(member, order(member))
    # A second enterprise paid at the mock merchant, notification not delivered yet.
    merchant = rt.current(UUID(a.get("/api/auth/me").json()["tenant_id"]))
    raw, signature = gw.server.call(merchant.pay(UUID(order(w))))
    assert db.balance(second).balance_micro == 0
    with gw.client(kb) as client:
        assert client.post(CHAT, json=chat_body(MODEL)).status_code == 200
    # A complete empty export against B's known usage produces a reviewable difference.
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    path = "/api/admin/reconciliation/"
    upload = dict(
        date=day,
        source_confirmed=True,
        manifest=json.dumps(dict(date=day, scope="all", complete=True, total=0, pages=["p.json"])),
        pages={"p.json": json.dumps(dict(state="OK", body=dict(total=0, data=[])))},
    )
    run = post(b, path + "upload", upload).json()["run_id"]
    finding = b.get(path + "runs/" + run).json()["findings"][0]
    assert (
        post(
            b,
            path + "findings/" + finding["id"] + "/review",
            dict(reason="offline drill", conclusion="follow_up"),
        ).status_code
        == 200
    )
    assert a.get(path + "runs/" + run).status_code == 404

    async def uncertain():
        async with rt.primary() as session:
            principal = await directory.lookup(session, hash_key(kb))
            model = (await directory.routes(session, principal.tenant_id))[0]
        assert (
            await rt.balances.hold(
                "uncertain", other, 1000, snapshot=directory.hold_snapshot(principal, model)
            )
        ).ok
        async with rt.primary.begin() as session:
            await rt.dispatch(session, "uncertain", principal)

    gw.server.call(uncertain())

    async def offline(*args):
        raise ConnectionError

    with monkeypatch.context() as m:
        m.setattr(rt.balances, "settle", offline)
        with gw.client(ka) as client:
            assert client.post(CHAT, json=chat_body(MODEL)).status_code == 200
        gw.server.stop()
        assert not gw.server._thread.is_alive()
    journal = gw.settings.settlement_journal_path
    pending, broken = SettlementJournal(journal).load(inspect_only=True)
    assert not broken and len(pending) == 1 and db.balance(cid).reserved_micro > 0
    assert len(fake_upstream.state.requests) == 2
    original = snapshot(db)
    for table in (
        "reconciliation_runs",
        "reconciliation_findings",
        "payment_callbacks",
        "audit_events",
        "usage_records",
        "request_dispatches",
    ):
        assert original[0][table][0] > 0
    restored = url.set(database=f"h8_{uuid4().hex}_test")
    target = Db(str(restored))
    archive = tmp_path / "backup.dump"
    dest = tmp_path / "restore" / journal.name
    dest.parent.mkdir(mode=0o700)
    shutil.copy2(journal, dest)
    args = ["-h", url.host, "-p", str(url.port), "-U", url.username, "-w"]
    env = {k: os.environ[k] for k in ("PATH", "PGPASSWORD") if k in os.environ}
    subprocess.run(["pg_dump", *args, "-Fc", "-f", archive, url.database], check=True, env=env)
    if bundle is not None:
        archive, dest = bundle(archive, dest, args, env, url.database)
    subprocess.run(["createdb", *args, "-T", "template0", restored.database], check=True, env=env)
    subprocess.run(
        ["pg_restore", *args, "-1", "-d", restored.database, archive], check=True, env=env
    )
    assert (
        original == snapshot(target) == snapshot(db) and dest.read_bytes() == journal.read_bytes()
    )
    settings = gw.settings.model_copy(
        update={"database_url": SecretStr(str(restored)), "settlement_journal_path": dest}
    )
    with (
        pytest.raises(RuntimeError, match="explicit operational binding"),
        TestClient(create_app(settings)),
    ):
        pytest.fail("ordinary launcher took over EF")
    assert original == snapshot(target)
    for attempt in range(2):
        driver = Operating(rt.scopes, rt.signers)
        with TestClient(create_app(settings, exercise=driver), client=("127.0.0.1", 50000)) as app:
            assert app.get("/healthz").status_code == 200
            assert (
                app.post(
                    "/payments/mock/notify", content=raw, headers={"x-mock-signature": signature}
                ).status_code
                == 200
            )
        assert len(target.ledger(second)) == 1 and target.balance(other).reserved_micro == 1000
        assert SettlementJournal(dest).load(inspect_only=True) == ({}, [])
        assert (
            target.balance(cid).balance_micro == 9999289 and target.balance(cid).reserved_micro == 0
        )
        assert (
            target.balance(second).balance_micro == 10000000
            and target.balance(other).balance_micro == 9999052
        )
        assert len(target.ledger(cid)) == 2 and not target.verify()
        assert len(fake_upstream.state.requests) == 2
        if not attempt:
            # Simulate loss of the completion marker after a committed charge.
            SettlementJournal(dest).append(next(iter(pending.values())))
    assert snapshot(db) == original and SettlementJournal(journal).load(inspect_only=True) == (
        pending,
        [],
    )
    assert snapshot(target) != original  # now divergent: no automatic rollback allowed
