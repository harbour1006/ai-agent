"""One transaction on a stopped, approved replica. No fallback to DATABASE_URL."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.journal import SettlementJournal
from app.db.models import AuditEvent, Customer, Tenant, User, utcnow
from scripts.mt_preflight import blocked, fingerprint, journal_digest, replica, snapshot, source_id


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate manifest field")
    return obj


class Member(BaseModel, extra="forbid"):
    id: UUID
    role: Literal["super_admin", "operator", "finance", "customer"]
    customer_id: UUID | None


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: Literal["mt-a-1"]
    revision: Literal["0009"]
    environment: Literal["test", "rehearsal"]
    source: str
    snapshot: str
    approved_by: str = Field(min_length=1, max_length=100)
    approved_at: AwareDatetime
    expires_at: AwareDatetime
    evidence: str = Field(min_length=1, max_length=200)
    sole_owner_verified: Literal[True]
    callbacks_reconciled: Literal[True]
    backup_verified: Literal[True]
    tenant_id: UUID
    code: str = Field(pattern=r"^[a-z0-9-]{3,48}$")
    name: str = Field(min_length=1, max_length=100)
    users: list[Member]
    customers: list[UUID]

    def validate_scope(self, db):
        # Use only columns present at both revisions. Same role, same enterprise, no transfers.
        rows = db.execute(select(User.id, User.role, User.customer_id, User.status)).all()
        actual = {(u.id, u.role, u.customer_id) for u in rows}
        expected = {(u.id, u.role, u.customer_id) for u in self.users}
        customers = set(db.scalars(select(Customer.id)))
        if (
            not any(u.role == "super_admin" and u.status == "active" for u in rows)
            or len(expected) != len(self.users)
            or actual != expected
            or customers != set(self.customers)
            or len(customers) != len(self.customers)
        ):
            raise ValueError


def migrate(db, manifest, args, source):
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL search_path TO public")
        db.exec_driver_sql("SELECT pg_advisory_xact_lock(80610)")
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    if revision == "0010":
        receipt = db.scalar(
            select(AuditEvent.details).where(
                AuditEvent.action == "mt.apply",
                AuditEvent.identity_scope == "platform",
                AuditEvent.object_id == str(manifest.tenant_id),
            )
        )
        owner = db.scalar(
            select(Tenant.id).where(
                Tenant.id == manifest.tenant_id,
                Tenant.code == manifest.code,
                Tenant.legacy_verified.is_(True),
            )
        )
        if owner and receipt and receipt.get("digest") == args.approved_digest:
            return "already_applied"
        raise ValueError
    if revision != "0009":
        raise ValueError

    initial_journal = journal_digest(args.journal)

    def verify(conn):
        report = snapshot(conn)
        pending, damaged = SettlementJournal(args.journal).load(inspect_only=True)
        report.update(
            environment=args.environment,
            cutover_authorized=False,
            source=source,
            journal_digest=initial_journal,
            journal=dict(pending=len(pending), damaged=len(damaged)),
        )
        if (
            blocked(report)
            or pending
            or damaged
            or fingerprint(report) != manifest.snapshot
            or not manifest.approved_at <= utcnow() < manifest.expires_at
        ):
            raise ValueError
        manifest.validate_scope(conn)
        return dict(
            id=manifest.tenant_id, name=manifest.name, code=manifest.code, status="disabled"
        )

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes.update(configure_logging=False, connection=db, verify_mt_copy=verify)
    command.upgrade(config, "0010")
    if (
        journal_digest(args.journal) != initial_journal
        or not manifest.approved_at <= utcnow() < manifest.expires_at
    ):
        raise ValueError("approval or journal changed during mapping")
    manifest.validate_scope(db)
    if db.dialect.name == "sqlite" and db.exec_driver_sql("PRAGMA foreign_key_check").first():
        raise ValueError
    for model in (Customer, User):
        if db.scalar(
            select(model.id).where(model.tenant_id.is_distinct_from(manifest.tenant_id)).limit(1)
        ):
            raise ValueError
    db.execute(
        AuditEvent.__table__.insert().values(
            id=uuid4(),
            identity_scope="platform",
            operator=args.operator,
            action="mt.apply",
            object_type="tenant",
            object_id=str(manifest.tenant_id),
            details={
                "source": "cli",
                "digest": args.approved_digest,
                "snapshot": manifest.snapshot,
            },
        )
    )
    return "applied"


async def _apply(args, raw):
    url = replica(raw, args.environment)
    source = source_id(url)
    data = args.manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != args.approved_digest:
        raise ValueError
    payload = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(payload, dict) or any(
        payload.get(flag) is not True
        for flag in ("sole_owner_verified", "callbacks_reconciled", "backup_verified")
    ):
        raise ValueError
    manifest = Approval.model_validate(payload)
    if (
        source != manifest.source
        or args.environment != manifest.environment
        or not manifest.name.isprintable()
        or not manifest.approved_at <= utcnow() < manifest.expires_at
    ):
        raise ValueError
    # Validate the actual target again, not the spelling of a symlink in the source URL.
    target = make_url(raw)
    if target.drivername == "sqlite+aiosqlite":
        target = url.update_query_dict({"mode": "rw"})
    engine = create_async_engine(target, hide_parameters=True)
    try:
        async with engine.begin() as db:
            return await db.run_sync(migrate, manifest, args, source)
    finally:
        await engine.dispose()


def apply_copy(args, database_url):
    try:
        print(asyncio.run(_apply(args, database_url or os.environ["MT_REPLICA_URL"])))
        return 0
    except Exception:
        print("映射未确认成功，请检查副本、审批水位与回执；禁止强制切换", file=sys.stderr)
        return 1
