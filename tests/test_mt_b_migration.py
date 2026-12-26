"""Independent MT-A -> MT-B approvals on a stopped synthetic non-empty copy."""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core.journal import Done, SettlementJournal
from app.db.models import ApiKey, AuditEvent, User, utcnow
from scripts import mt_enterprise
from scripts.gwctl import main_async
from tests.mt_seed import SELF, self_mapping
from tests.test_migrations import _config


@pytest.mark.empty_scope
def test_approval_chain(db, tmp_path, capsys, monkeypatch):
    config = _config(db.url)
    command.downgrade(config, "0009")
    uid = uuid4()
    journal = tmp_path / "journal"
    manifest = tmp_path / "manifest"
    SettlementJournal(journal).append(Done(done="req_synthetic"))
    flags = ["--environment", "test", "--journal", str(journal)]

    def preflight(name):
        capsys.readouterr()
        assert asyncio.run(main_async([name, *flags, "--dry-run"], db.url)) == 0
        return json.loads(capsys.readouterr().out)

    def apply_args(name, approved):
        raw = json.dumps(approved).encode()
        manifest.write_bytes(raw)
        return [
            name,
            *flags,
            "--apply",
            "--operator",
            "tester",
            "--manifest",
            str(manifest),
            "--approved-digest",
            hashlib.sha256(raw).hexdigest(),
        ]

    async def seed(repo):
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

    async def inspect(repo):
        async with repo._sessions() as session:
            return (await session.scalars(select(ApiKey))).all(), (
                await session.scalars(select(AuditEvent.action))
            ).all()

    try:
        db.run(seed)
        key = db.legacy_key()
        original = (db.balance(key.customer_id), [e.id for e in db.ledger(key.customer_id)])
        old = preflight("mt-preflight")
        base = dict(
            environment="test",
            source=old["source"],
            approved_by="fixture",
            approved_at=utcnow().isoformat(),
            expires_at=(utcnow() + timedelta(hours=1)).isoformat(),
            evidence="fixture",
            backup_verified=True,
            callbacks_reconciled=True,
            tenant_id=str(SELF),
            customers=[str(key.customer_id)],
        )
        a = dict(
            **base,
            version="mt-a-1",
            revision="0009",
            snapshot=old["snapshot"],
            sole_owner_verified=True,
            code="local",
            name="self",
            users=[dict(id=str(uid), role="super_admin", customer_id=None)],
        )
        assert asyncio.run(main_async(apply_args("mt-apply", a), db.url)) == 0
        with pytest.raises(RuntimeError, match="approved MT-B"):
            command.upgrade(config, "head")
        sqlite = db.url.startswith("sqlite")
        if sqlite:
            source = Path(make_url(db.url).database)
            before = source.read_bytes()
        state = journal.read_bytes()
        report = preflight("mt-b-preflight")
        assert len(report["tables"]) == 23 and not report["cutover_authorized"]
        assert state == journal.read_bytes()
        if sqlite:
            assert before == source.read_bytes()
        b = dict(
            **base, version="mt-b-1", revision="0010", snapshot=report["snapshot"], stopped=True
        )

        def apply(**changes):
            return asyncio.run(main_async(apply_args("mt-b-apply", b | changes), db.url))

        for bad in (
            dict(customers=[]),
            dict(customers=base["customers"] * 2),
            dict(tenant_id=str(uuid4())),
            dict(source="other"),
            dict(expires_at=utcnow().isoformat()),
            dict(snapshot=old["snapshot"]),
            dict(stopped=1),
        ):
            assert apply(**bad) == 1
        original_scan = mt_enterprise.scan_tables

        def interrupted(conn, rev, tables, **kwargs):
            if rev == "0011":
                raise RuntimeError("interrupted after DDL")
            return original_scan(conn, rev, tables, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(mt_enterprise, "scan_tables", interrupted)
            assert apply() == 1
        assert preflight("mt-b-preflight") == report
        SettlementJournal(journal).append(Done(done="req_changed"))
        assert apply() == 1
        b["snapshot"] = preflight("mt-b-preflight")["snapshot"]
        args = apply_args("mt-b-apply", b)

        async def race():
            return await asyncio.gather(main_async(args, db.url), main_async(args, db.url))

        assert asyncio.run(race()) == [0, 0]
        assert apply() == 0 and apply(evidence="different") == 1
        keys, events = db.run(inspect)
        assert len(keys) == 1 and keys[0].tenant_id == SELF and keys[0].id == key.key_id
        assert sorted(events) == ["mt.apply", "mt.b.apply"]
        assert original == (db.balance(key.customer_id), [e.id for e in db.ledger(key.customer_id)])
        with pytest.raises(RuntimeError, match="non-empty identity"):
            command.downgrade(config, "0010")
    finally:
        config.attributes.update(
            verify_mt_copy=self_mapping,
            verify_mt_b=self_mapping,
            verify_mt_cd=self_mapping,
            verify_mt_ef=self_mapping,
        )
        command.upgrade(config, "head")
