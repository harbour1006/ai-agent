"""EF preflight and approval. Stopped, isolated synthetic copies only."""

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
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.models import (
    AuditEvent,
    Merchant,
    OperatingScope,
    OrderScope,
    PurchasePermit,
    Tenant,
    TopupOrder,
    UserInvitation,
    UserSession,
    utcnow,
)
from scripts.mt_apply import unique_fields
from scripts.mt_cd import ADDED, Evidence
from scripts.mt_enterprise import TABLES, inventory
from scripts.mt_preflight import journal_digest, read_only, replica, scan_tables, source_id

SOURCE = TABLES | ADDED
TARGET = "0015"
NEW = {
    "run_scopes",
    "snapshot_scopes",
    "operating_scopes",
    "mock_merchants",
    "request_dispatches",
    "request_scopes",
    "order_scopes",
    "operating_keys",
    "funds_grants",
}


class Owner(BaseModel, extra="forbid"):
    tenant_id: UUID
    subject: UUID
    merchant: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    version: int = Field(strict=True, ge=1, default=1)


class Approval(Evidence):
    version: Literal["mt-ef-1"]
    revision: Literal["0013"]
    stopped: StrictBool
    backup_verified: StrictBool
    callbacks_reconciled: StrictBool
    snapshot: str
    owners: list[Owner] = Field(min_length=1)


def report(db, args, source):
    return inventory(
        db, SimpleNamespace(journal=args.journal, environment="test"), source, cd=True, ef=True
    )


def enroll(db, proof):
    approved = {o.tenant_id: o.subject for o in proof.owners}
    existing = dict(db.execute(select(PurchasePermit.tenant_id, PurchasePermit.subject)).all())
    legacy = db.scalar(select(Tenant.id).where(Tenant.self_operated, Tenant.legacy_verified))
    if existing != approved or legacy not in approved or len(approved) != len(proof.owners):
        raise ValueError
    for o in proof.owners:
        db.execute(
            OperatingScope.__table__.insert().values(tenant_id=o.tenant_id, subject=o.subject)
        )
        if o.merchant:
            db.execute(
                Merchant.__table__.insert().values(
                    tenant_id=o.tenant_id, identity=o.merchant, version=o.version
                )
            )
    old = next(o for o in proof.owners if o.tenant_id == legacy)
    for order in db.execute(
        select(TopupOrder.id, TopupOrder.customer_id, TopupOrder.merchant, TopupOrder.channel)
    ):
        if not old.merchant or order.merchant != old.merchant or order.channel != "mock":
            raise ValueError
        db.execute(
            OrderScope.__table__.insert().values(
                order_id=order.id,
                tenant_id=legacy,
                customer_id=order.customer_id,
                merchant=old.merchant,
                version=old.version,
                origin="legacy",
            )
        )


def migrate(db, args, source, proof):
    pg = db.dialect.name == "postgresql"
    if pg:
        db.exec_driver_sql("SET LOCAL search_path TO public")
        db.exec_driver_sql("SELECT pg_advisory_xact_lock(80614)")
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    proof.validate_window(source)
    if not (proof.stopped and proof.backup_verified and proof.callbacks_reconciled):
        raise ValueError
    rev = db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    if rev == TARGET:
        receipt = db.execute(
            select(AuditEvent.details).where(
                AuditEvent.identity_scope == "platform", AuditEvent.action == "mt.ef.apply"
            )
        ).scalar_one()
        if receipt.get("digest") != args.approved_digest:
            raise ValueError
        return "already_applied"
    if rev != "0013":
        raise ValueError
    if pg:
        db.exec_driver_sql("LOCK TABLE " + ",".join(sorted(SOURCE)) + " IN ACCESS EXCLUSIVE MODE")
    before = report(db, args, source)
    if before["blocked"] or before["snapshot"] != proof.snapshot:
        raise ValueError
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes.update(configure_logging=False, connection=db, verify_mt_ef=lambda c: c is db)
    command.upgrade(cfg, TARGET)
    enroll(db, proof)
    after = scan_tables(db, TARGET, SOURCE | NEW)
    if (
        any(before["tables"][t] != after["tables"][t] for t in SOURCE)
        or journal_digest(args.journal) != before["journal_digest"]
    ):
        raise ValueError
    proof.validate_window(source)
    now = utcnow()
    db.execute(
        update(UserSession)
        .where(UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason="mt_ef_cutover")
    )
    db.execute(
        update(UserInvitation)
        .where(UserInvitation.used_at.is_(None), UserInvitation.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        AuditEvent.__table__.insert().values(
            id=uuid4(),
            identity_scope="platform",
            operator=args.operator,
            action="mt.ef.apply",
            object_type="migration",
            object_id=TARGET,
            details={"snapshot": proof.snapshot, "digest": args.approved_digest},
        )
    )
    return "applied"


async def execute(args, database_url):
    try:
        url = replica(database_url or os.environ["MT_REPLICA_URL"], "test")
        source = source_id(url)
        dry = args.group == "mt-ef-preflight"
        if not dry:
            raw = args.manifest.read_bytes()
            if hashlib.sha256(raw).hexdigest() != args.approved_digest:
                raise ValueError
            proof = Approval.model_validate(
                json.loads(raw.decode(), object_pairs_hook=unique_fields)
            )
            proof.validate_window(source)
            if url.drivername == "sqlite+aiosqlite":
                url = url.update_query_dict({"mode": "rw"})
        engine = create_async_engine(url, hide_parameters=True)
        try:
            if dry:
                async with engine.connect() as conn:
                    await read_only(conn)
                    r = await conn.run_sync(report, args, source)
                print(json.dumps(r, sort_keys=True))
                return 2 if r["blocked"] else 0
            async with engine.begin() as conn:
                result = await conn.run_sync(migrate, args, source, proof)
            print(result)
            return 0
        finally:
            await engine.dispose()
    except Exception:
        print("未确认成功：检查隔离副本、审批范围、原账与日志水位", file=sys.stderr)
        return 1
