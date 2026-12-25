"""Controlled local registration and stopped-copy upgrade. No web process or .env fallback."""

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from pydantic import AwareDatetime, BaseModel, Field, StrictBool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.invitations import lock_admin
from app.core.procurement import Registration, register
from app.db.models import AuditEvent, Tenant, UserInvitation, UserSession, utcnow
from scripts.mt_apply import unique_fields
from scripts.mt_enterprise import TABLES, inventory
from scripts.mt_preflight import journal_digest, read_only, replica, scan_tables, source_id

HEAD = "0013"
ADDED = {
    "tenant_directories",
    "tenant_models",
    "tenant_prices",
    "exercise_grants",
    "exercise_keys",
    "purchase_permits",
    "purchase_bindings",
    "credential_refs",
}


class Evidence(BaseModel, extra="forbid", str_strip_whitespace=True):
    source: str
    approved_by: str = Field(min_length=1, max_length=100)
    approved_at: AwareDatetime
    expires_at: AwareDatetime
    evidence: str = Field(min_length=1, max_length=200)

    def validate_window(self, source):
        if self.source != source or not self.approved_at <= utcnow() < self.expires_at:
            raise ValueError


class Resource(Evidence):
    version: Literal["mt-c-1"]
    grant: Registration


class Migration(Evidence):
    version: Literal["mt-cd-1"]
    revision: Literal["0011"]
    snapshot: str
    legacy_tenant: UUID | None
    legacy_subject: UUID | None
    backup_verified: StrictBool
    stopped: StrictBool
    callbacks_reconciled: StrictBool


def report(conn, args, source):
    return inventory(
        conn, SimpleNamespace(journal=args.journal, environment="test"), source, cd=True
    )


def migrate(db, args, proof, source):
    pg = db.dialect.name == "postgresql"
    if pg:
        db.exec_driver_sql("SET LOCAL search_path TO public")
        db.exec_driver_sql("SELECT pg_advisory_xact_lock(80612)")
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    proof.validate_window(source)
    if not (proof.backup_verified and proof.stopped and proof.callbacks_reconciled):
        raise ValueError
    rev = db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    if rev == HEAD:
        details = db.execute(
            select(AuditEvent.details).where(
                AuditEvent.action == "mt.cd.apply", AuditEvent.identity_scope == "platform"
            )
        ).scalar_one()
        if details.get("digest") != args.approved_digest:
            raise ValueError
        return "already_applied"
    if rev != "0011":
        raise ValueError
    if pg:
        db.exec_driver_sql("LOCK TABLE " + ",".join(sorted(TABLES)) + " IN ACCESS EXCLUSIVE MODE")
    before = report(db, args, source)
    owner = db.scalar(select(Tenant.id).where(Tenant.legacy_verified, Tenant.self_operated))
    if (
        before["blocked"]
        or proof.snapshot != before["snapshot"]
        or owner != proof.legacy_tenant
        or bool(owner) != bool(proof.legacy_subject)
    ):
        raise ValueError
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes.update(configure_logging=False, connection=db, verify_mt_cd=lambda c: c is db)
    command.upgrade(cfg, HEAD)
    after = scan_tables(db, HEAD, TABLES | ADDED)
    if (
        any(after["tables"][t] != before["tables"][t] for t in TABLES)
        or journal_digest(args.journal) != before["journal_digest"]
    ):
        raise ValueError
    proof.validate_window(source)
    now = utcnow()
    db.execute(
        update(UserSession)
        .where(UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason="mt_cd_cutover")
    )
    db.execute(
        update(UserInvitation)
        .where(UserInvitation.used_at.is_(None), UserInvitation.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    if owner:
        from app.db.models import PurchasePermit

        db.execute(
            PurchasePermit.__table__.insert().values(
                tenant_id=owner,
                subject=proof.legacy_subject,
                alias="legacy",
                max_capacity=32,
                ceiling=32,
                capacity=32,
                permitted=False,
            )
        )
    db.execute(
        AuditEvent.__table__.insert().values(
            id=uuid4(),
            identity_scope="platform",
            operator=args.operator,
            action="mt.cd.apply",
            object_type="migration",
            object_id=HEAD,
            details={"digest": args.approved_digest, "snapshot": proof.snapshot},
        )
    )
    return "applied"


async def execute(args, database_url):
    try:
        url = replica(database_url or os.environ["MT_REPLICA_URL"], "test")
        source = source_id(url)
        dry = args.group == "mt-cd-preflight"
        resource = args.group == "mt-c-register"
        if not dry:
            data = args.manifest.read_bytes()
            if hashlib.sha256(data).hexdigest() != args.approved_digest:
                raise ValueError
            proof = (Resource if resource else Migration).model_validate(
                json.loads(data.decode(), object_pairs_hook=unique_fields)
            )
            proof.validate_window(source)
            if url.drivername == "sqlite+aiosqlite":
                url = url.update_query_dict({"mode": "rw"})
        engine = create_async_engine(url, hide_parameters=True)
        try:
            if dry:
                async with engine.connect() as conn:
                    await read_only(conn)
                    result = await conn.run_sync(report, args, source)
                    print(json.dumps(result, sort_keys=True))
                    return 2 if result["blocked"] else 0
            if resource:
                async with async_sessionmaker(engine).begin() as db:
                    await lock_admin(db)
                    proof.validate_window(source)
                    target = await db.get(Tenant, proof.grant.tenant_id)
                    if not target or (target.self_operated and not target.legacy_verified):
                        raise ValueError
                    from app.db.models import PurchasePermit

                    reserved = await db.scalar(
                        select(PurchasePermit.tenant_id).join(Tenant).where(Tenant.legacy_verified)
                    )
                    if (
                        not target.self_operated
                        and not reserved
                        and await db.scalar(select(Tenant.id).where(Tenant.legacy_verified))
                    ):
                        raise ValueError
                    status = await register(
                        db, proof.grant, args.operator, approval=args.approved_digest
                    )
                print(status)
            else:
                async with engine.begin() as conn:
                    status = await conn.run_sync(migrate, args, proof, source)
                print(status)
            return 0
        finally:
            await engine.dispose()
    except Exception:
        print("操作未确认，请核对授权、版本、水位与回执", file=sys.stderr)
        return 1
