import asyncio
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from alembic import command

from app.core.journal import Done, SettlementJournal
from app.core.procurement import register
from app.db.models import utcnow
from app.db.repo import Repository
from scripts import mt_ef
from scripts.gwctl import main_async
from tests.mt_seed import SELF, self_mapping, self_tenant
from tests.test_migrations import _config
from tests.test_mt_c import grant, identities


@pytest.mark.empty_scope
def test_ef_cutover(db, tmp_path, monkeypatch, capsys):
    cfg = _config(db.url)
    command.downgrade(cfg, "0013")

    async def seed(repo):
        async with repo._sessions.begin() as session:
            session.add(self_tenant())

    async def enroll(repo, g):
        async with repo._sessions.begin() as session:
            await register(session, g, "tester")
        return (
            await Repository(repo._sessions, management_owner=g.tenant_id).create_customer("same")
        ).id

    try:
        db.run(seed)
        a, b, _ = identities(db)
        gs = [grant(t) for t in (SELF, a, b)]
        monkeypatch.setenv("MT_B_TENANTS", json.dumps({str(a): [], str(b): []}))
        ids = [db.run(lambda repo, g=g: enroll(repo, g)) for g in gs]
        db.credit(ids[0], 1234567)
        journal = tmp_path / "journal"
        SettlementJournal(journal).append(Done(done="fixture"))

        def report():
            capsys.readouterr()
            assert (
                asyncio.run(
                    main_async(["mt-ef-preflight", "--dry-run", "--journal", str(journal)], db.url)
                )
                == 0
            )
            return json.loads(capsys.readouterr().out)

        initial = report()
        assert len(initial["tables"]) == 31 and initial == report()
        now = utcnow()
        manifest = dict(
            version="mt-ef-1",
            revision="0013",
            source=initial["source"],
            snapshot=initial["snapshot"],
            approved_at=now.isoformat(),
            expires_at=(now + timedelta(hours=1)).isoformat(),
            approved_by="fixture",
            evidence="test",
            stopped=True,
            backup_verified=True,
            callbacks_reconciled=True,
            owners=[
                dict(tenant_id=str(g.tenant_id), subject=str(g.subject), merchant=uuid4().hex)
                for g in gs
            ],
        )

        def args(**changes):
            file = tmp_path / "approved"
            raw = json.dumps(manifest | changes).encode()
            file.write_bytes(raw)
            return [
                "mt-ef-apply",
                "--apply",
                "--journal",
                str(journal),
                "--manifest",
                str(file),
                "--approved-digest",
                hashlib.sha256(raw).hexdigest(),
                "--operator",
                "local",
            ]

        for bad in [
            dict(stopped=False),
            dict(owners=manifest["owners"][1:]),
            dict(snapshot="other"),
            dict(source="other"),
            dict(expires_at=now.isoformat()),
        ]:
            assert asyncio.run(main_async(args(**bad), db.url)) == 1
        with pytest.raises(RuntimeError, match="approved MT-EF"):
            command.upgrade(cfg, "head")

        def fail(*args):
            raise RuntimeError("after DDL")

        with monkeypatch.context() as patch:
            patch.setattr(mt_ef, "enroll", fail)
            assert asyncio.run(main_async(args(), db.url)) == 1
        assert report() == initial
        SettlementJournal(journal).append(Done(done="drift"))
        assert asyncio.run(main_async(args(), db.url)) == 1
        manifest["snapshot"] = report()["snapshot"]
        flags = args()

        async def race():
            return await asyncio.gather(main_async(flags, db.url), main_async(flags, db.url))

        assert asyncio.run(race()) == [0, 0]
        assert asyncio.run(main_async(args(evidence="changed"), db.url)) == 1
        assert [db.balance(i).balance_micro for i in ids] == [1234567, 0, 0]
        with pytest.raises(RuntimeError):
            command.downgrade(cfg, "0013")
    finally:
        cfg.attributes["verify_mt_ef"] = self_mapping
        command.upgrade(cfg, "head")
