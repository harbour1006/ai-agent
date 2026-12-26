"""Stopped mixed 0011 copies, separate approval, rollback and retry."""

import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import select

from app.core.journal import Done, SettlementJournal
from app.db.models import AuditEvent, PurchasePermit, utcnow
from app.db.repo import Repository
from scripts import mt_cd
from scripts.gwctl import main_async
from tests.mt_seed import SELF, self_mapping, self_tenant
from tests.test_migrations import _config
from tests.test_mt_c import identities


@pytest.mark.empty_scope
def test_mixed_copy(db, tmp_path, monkeypatch, capsys):
    cfg = _config(db.url)
    command.downgrade(cfg, "0011")

    async def owner(repo):
        async with repo._sessions.begin() as session:
            session.add(self_tenant())

    async def customer(repo, tid):
        r = Repository(repo._sessions, management_owner=tid)
        c = await r.create_customer("same")
        await r.issue_key(c.id, "test", ["demo"], 1, 1)
        return c.id

    async def receipts(repo):
        async with repo._sessions() as session:
            return (
                await session.scalars(select(AuditEvent).where(AuditEvent.action == "mt.cd.apply"))
            ).all(), await session.get(PurchasePermit, SELF)

    try:
        db.run(owner)
        a, b, _ = identities(db)
        monkeypatch.setenv("MT_B_TENANTS", json.dumps({str(a): ["demo"], str(b): ["demo"]}))
        ids = [db.run(lambda repo, tid=tid: customer(repo, tid)) for tid in (a, b)]
        s = db.issue_key()
        before = db.balance(s.customer_id)
        journal = tmp_path / "journal"
        SettlementJournal(journal).append(Done(done="mix"))
        flags = ["--journal", str(journal)]

        def check():
            capsys.readouterr()
            assert asyncio.run(main_async(["mt-cd-preflight", "--dry-run", *flags], db.url)) == 0
            return json.loads(capsys.readouterr().out)

        r = check()
        assert len(r["tables"]) == 23 and check() == r
        assert r["tables"]["customers"]["rows"] == 3
        with pytest.raises(RuntimeError, match="approved MT-CD"):
            command.upgrade(cfg, "head")
        now = utcnow()
        proof = dict(
            version="mt-cd-1",
            revision="0011",
            source=r["source"],
            snapshot=r["snapshot"],
            approved_by="fixture",
            evidence="test",
            approved_at=now.isoformat(),
            expires_at=(now + timedelta(hours=1)).isoformat(),
            legacy_tenant=str(SELF),
            legacy_subject=str(uuid4()),
            backup_verified=True,
            stopped=True,
            callbacks_reconciled=True,
        )

        def arguments(**changes):
            blob = json.dumps(proof | changes).encode()
            file = tmp_path / "approval"
            file.write_bytes(blob)
            args = [
                "mt-cd-apply",
                *flags,
                "--manifest",
                str(file),
                "--approved-digest",
                hashlib.sha256(blob).hexdigest(),
                "--apply",
                "--operator",
                "fixture",
            ]
            return args

        def apply(**changes):
            return asyncio.run(main_async(arguments(**changes), db.url))

        for bad in (
            dict(legacy_tenant=str(a)),
            dict(legacy_subject=None),
            dict(snapshot="stale"),
            dict(source="other"),
            dict(stopped=False),
            dict(expires_at=now.isoformat()),
        ):
            assert apply(**bad) == 1

        def fail(*args, **kwargs):
            raise RuntimeError("after ddl")

        with monkeypatch.context() as patch:
            patch.setattr(mt_cd, "scan_tables", fail)
            assert apply() == 1
        assert check() == r
        args = arguments()

        async def race():
            return await asyncio.gather(main_async(args, db.url), main_async(args, db.url))

        assert asyncio.run(race()) == [0, 0]
        assert apply() == 0 and apply() == 0 and apply(evidence="other") == 1
        events, p = db.run(receipts)
        assert len(events) == 1 and str(p.subject) == proof["legacy_subject"]
        assert db.balance(s.customer_id) == before
        assert all(db.balance(cid).balance_micro == 0 for cid in ids)
        with pytest.raises(RuntimeError, match="non-empty identity"):
            command.downgrade(cfg, "0011")
    finally:
        cfg.attributes["verify_mt_cd"] = self_mapping
        cfg.attributes["verify_mt_ef"] = self_mapping
        command.upgrade(cfg, "head")
