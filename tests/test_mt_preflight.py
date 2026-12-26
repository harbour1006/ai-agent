import asyncio
import json
import sqlite3
import stat

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.journal import Done, SettlementJournal
from scripts.gwctl import main_async
from scripts.mt_preflight import SOURCE, replica
from tests.conftest import ROOT


@pytest.fixture
def copy_0009(tmp_path):
    source = tmp_path / "copy_test.sqlite3"
    url = f"sqlite+aiosqlite:///{source}"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    config.attributes["configure_logging"] = False
    command.upgrade(config, "0009")
    with sqlite3.connect(source) as db:
        db.execute(
            "INSERT INTO customers VALUES (?, ?, 'active', CURRENT_TIMESTAMP)",
            ("a" * 32, "private company"),
        )
        db.execute("INSERT INTO customer_balances VALUES (?,0,0,CURRENT_TIMESTAMP)", ("a" * 32,))
    journal = tmp_path / "journal"
    SettlementJournal(journal).append(Done(done="private request"))
    journal.chmod(0o400)
    return source, url, journal


def cli(journal, url=None):
    return asyncio.run(
        main_async(
            ["mt-preflight", "--environment", "test", "--journal", str(journal), "--dry-run"], url
        )
    )


def test_offline_read_only(copy_0009, capsys):
    source, url, journal = copy_0009
    before = source.read_bytes(), journal.read_bytes()
    assert cli(journal, url) == 0
    output = capsys.readouterr().out
    assert "private" not in output
    report = json.loads(output)
    assert report["cutover_authorized"] is False
    assert report["risks"]["unmapped_customers"] == 1
    assert set(report["tables"]) == SOURCE
    assert len(SOURCE) == 22
    assert cli(journal, url) == 0
    assert capsys.readouterr().out == output
    assert (source.read_bytes(), journal.read_bytes()) == before
    assert stat.S_IMODE(journal.stat().st_mode) == 0o400


async def test_database_enforces_read_only(copy_0009):
    _, url, _ = copy_0009
    engine = create_async_engine(replica(url, "test"))
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError, match="readonly"):
                await conn.exec_driver_sql("DELETE FROM customers")
    finally:
        await engine.dispose()


def test_missing_damaged_or_wrong_source(copy_0009, monkeypatch, capsys):
    source, url, journal = copy_0009
    monkeypatch.delenv("MT_REPLICA_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    assert cli(journal) == 1
    assert cli(journal.with_suffix(".missing"), url) == 2
    assert not journal.with_suffix(".missing").exists()
    with sqlite3.connect(source) as db:
        db.execute("UPDATE customer_balances SET balance_micro=1")
    assert cli(journal, url) == 2
    assert (
        json.loads(capsys.readouterr().out.splitlines()[-1])["risks"]["inconsistent_accounts"] == 1
    )
    journal.chmod(0o600)
    journal.write_bytes(b"private broken tail")
    assert cli(journal, url) == 2
    with sqlite3.connect(source) as db:
        db.execute("UPDATE alembic_version SET version_num='0008'")
    assert cli(journal, url) == 1
    captured = capsys.readouterr()
    assert "private" not in captured.out + captured.err
    assert str(source) not in captured.out + captured.err


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://127.0.0.1/service",
        "postgresql+asyncpg://example.invalid/db_test",
        "postgresql+asyncpg://127.0.0.1/db_test?host=example.invalid",
        "postgresql+asyncpg://127.0.0.1/db_rehearsal",
    ],
)
def test_reject_before_connect(url):
    with pytest.raises(ValueError):
        replica(url, "test")


def test_mapping_requires_exact_approval(copy_0009, capsys, tmp_path, monkeypatch):
    import hashlib
    from datetime import timedelta
    from uuid import UUID, uuid4

    from app.db.models import utcnow

    source, url, journal = copy_0009
    uid = uuid4()
    with sqlite3.connect(source) as db:
        db.execute(
            """INSERT INTO users(id,username,username_normalized,email,email_normalized,
        display_name,role,status,password_hash,created_at,updated_at)
        VALUES (?,'local','local','local@example.org','local@example.org','local',
        'super_admin','active','unusable',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
            (uid.hex,),
        )
        db.execute(
            """INSERT INTO user_sessions(id,user_id,token_hash,created_at,last_active_at,expires_at)
        VALUES (?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
            (uuid4().hex, uid.hex, uuid4().hex),
        )
    assert cli(journal, url) == 0
    report = json.loads(capsys.readouterr().out)
    path = tmp_path / "approval.json"
    cid = UUID("a" * 32)
    owner = uuid4()
    approved = dict(
        version="mt-a-1",
        revision="0009",
        environment="test",
        source=report["source"],
        snapshot=report["snapshot"],
        approved_by="test",
        approved_at=utcnow().isoformat(),
        expires_at=(utcnow() + timedelta(hours=1)).isoformat(),
        evidence="fixture",
        sole_owner_verified=True,
        callbacks_reconciled=True,
        backup_verified=True,
        tenant_id=str(owner),
        code="owned",
        name="approved",
        customers=[str(cid)],
        users=[dict(id=str(uid), role="super_admin", customer_id=None)],
    )

    def apply(**changes):
        raw = json.dumps(approved | changes).encode()
        path.write_bytes(raw)
        return asyncio.run(
            main_async(
                [
                    "mt-apply",
                    "--apply",
                    "--manifest",
                    str(path),
                    "--operator",
                    "tester",
                    "--environment",
                    "test",
                    "--journal",
                    str(journal),
                    "--approved-digest",
                    hashlib.sha256(raw).hexdigest(),
                ],
                url,
            )
        )

    for invalid in [
        dict(backup_verified=1),
        dict(callbacks_reconciled=False),
        dict(customers=[]),
        dict(customers=[str(cid)] * 2),
        dict(source="other"),
        dict(snapshot="other"),
        dict(users=[]),
        dict(expires_at=utcnow().isoformat()),
    ]:
        assert apply(**invalid) == 1
    assert cli(journal, url) == 0
    assert json.loads(capsys.readouterr().out) == report
    # Interrupt after DDL and before receipt: the entire stopped copy must roll back.
    from scripts.mt_apply import Approval

    original = Approval.validate_scope

    def interrupt(self, conn):
        original(self, conn)
        if conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "0010":
            raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Approval, "validate_scope", interrupt)
        assert apply() == 1
    capsys.readouterr()
    assert cli(journal, url) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert apply() == 0
    assert apply() == 0
    assert apply(code="different") == 1
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT tenant_id,role FROM users").fetchone() == (
            owner.hex,
            "super_admin",
        )
        assert db.execute("SELECT tenant_id FROM customers").fetchone() == (owner.hex,)
        assert db.execute("SELECT revoked_at FROM user_sessions").fetchone()[0]
        assert db.execute(
            "SELECT count(*) FROM audit_events WHERE action='mt.apply'"
        ).fetchone() == (1,)
        assert db.execute("SELECT status FROM tenants").fetchone() == ("disabled",)


@pytest.mark.empty_scope
def test_parallel_mapping_pg(db, tmp_path, capsys):
    import hashlib
    from datetime import timedelta
    from uuid import uuid4

    from sqlalchemy import select

    from app.db.models import AuditEvent, User, utcnow
    from tests.mt_seed import self_mapping
    from tests.test_migrations import _config

    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL concurrent migration and append triggers")
    config = _config(db.url)
    command.downgrade(config, "0009")
    uid = uuid4()

    async def actor(repo):
        async with repo._sessions.begin() as session:
            await session.execute(
                User.__table__.insert().values(
                    id=uid,
                    username="local",
                    username_normalized="local",
                    email="local@example.org",
                    email_normalized="local@example.org",
                    display_name="local",
                    status="active",
                    password_hash="unusable",
                    role="super_admin",
                )
            )

    try:
        db.run(actor)
        key = db.legacy_key()
        before = db.balance(key.customer_id)
        journal = tmp_path / "journal"
        SettlementJournal(journal).append(Done(done="test"))
        assert cli(journal, db.url) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["risks"]["missing_append_triggers"] == 0
        path = tmp_path / "approved.json"
        approved = dict(
            version="mt-a-1",
            revision="0009",
            environment="test",
            source=report["source"],
            snapshot=report["snapshot"],
            approved_by="test",
            approved_at=utcnow().isoformat(),
            expires_at=(utcnow() + timedelta(hours=1)).isoformat(),
            evidence="fixture",
            sole_owner_verified=True,
            callbacks_reconciled=True,
            backup_verified=True,
            tenant_id=str(uuid4()),
            code="owned",
            name="approved",
            customers=[str(key.customer_id)],
            users=[dict(id=str(uid), role="super_admin", customer_id=None)],
        )
        raw = json.dumps(approved).encode()
        path.write_bytes(raw)
        args = [
            "mt-apply",
            "--apply",
            "--manifest",
            str(path),
            "--operator",
            "tester",
            "--environment",
            "test",
            "--journal",
            str(journal),
            "--approved-digest",
            hashlib.sha256(raw).hexdigest(),
        ]

        async def race():
            return await asyncio.gather(main_async(args, db.url), main_async(args, db.url))

        assert asyncio.run(race()) == [0, 0]
        assert db.balance(key.customer_id) == before

        async def check(repo):
            async with repo._sessions() as session:
                return (await session.scalars(select(AuditEvent.action))).all()

        assert db.run(check) == ["mt.apply"]
    finally:
        config.attributes["verify_mt_copy"] = self_mapping
        config.attributes["verify_mt_b"] = self_mapping
        config.attributes["verify_mt_cd"] = self_mapping
        config.attributes["verify_mt_ef"] = self_mapping
        command.upgrade(config, "head")
