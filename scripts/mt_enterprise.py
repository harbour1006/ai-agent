"""MT-B rehearsal only. Independent 0010 approval, no application startup or implicit URL."""

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from pydantic import AwareDatetime, BaseModel, Field, StrictBool
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.journal import SettlementJournal
from app.db.models import AuditEvent, Customer, UserInvitation, UserSession, utcnow
from scripts.mt_apply import unique_fields
from scripts.mt_preflight import (
    SOURCE,
    blocked,
    fingerprint,
    journal_digest,
    read_only,
    replica,
    scan_tables,
    source_id,
)

TABLES = SOURCE | {"tenants"}


class Approval(BaseModel, extra="forbid", str_strip_whitespace=True):
    version: Literal["mt-b-1"]
    revision: Literal["0010"]
    environment: Literal["test", "rehearsal"]
    source: str
    snapshot: str
    approved_by: str = Field(min_length=1, max_length=100)
    evidence: str = Field(min_length=1, max_length=200)
    approved_at: AwareDatetime
    expires_at: AwareDatetime
    backup_verified: StrictBool
    callbacks_reconciled: StrictBool
    stopped: StrictBool
    tenant_id: UUID | None
    customers: list[UUID]

    def validate_window(self):
        if not (
            self.stopped
            and self.backup_verified
            and self.callbacks_reconciled
            and self.approved_at <= utcnow() < self.expires_at
        ):
            raise ValueError


def inventory(db, args, source, *, cd=False, ef=False):
    if ef:
        from scripts.mt_cd import ADDED

        report = scan_tables(db, "0013", TABLES | ADDED)
    else:
        report = scan_tables(db, "0011" if cd else "0010", TABLES)
    risks = report["risks"]
    del risks["unmapped_customers"], risks["unmapped_users"]
    checks = {
        "unknown_owner": """SELECT count(*) FROM customers c LEFT JOIN tenants t ON t.id=c.tenant_id
            WHERE t.id IS NULL OR NOT t.legacy_verified OR NOT t.self_operated
            OR NOT t.onboarded""",
        "wrong_member": """SELECT count(*) FROM users u JOIN customers c ON u.customer_id=c.id
            WHERE c.tenant_id<>u.tenant_id OR u.role<>'customer'""",
        "first_admin": """SELECT count(*) FROM tenants t LEFT JOIN users u ON t.first_admin_id=u.id
            WHERE t.first_admin_id IS NOT NULL AND (u.id IS NULL OR u.role<>'super_admin'
                OR u.tenant_id<>t.id OR u.tenant_id IS NULL)""",
        "hold_mismatch": """SELECT count(*) FROM balance_holds h JOIN usage_records u
            ON u.request_id=h.request_id WHERE u.customer_id<>h.customer_id""",
        "transaction_mismatch": """SELECT count(*) FROM mock_payment_transactions m
            LEFT JOIN topup_orders o ON o.id=m.order_id WHERE o.id IS NULL
            OR m.customer_id<>o.customer_id OR m.merchant<>o.merchant
            OR m.currency<>o.currency OR m.amount_micro<>o.amount_micro""",
        "receipt_mismatch": """SELECT count(*) FROM admin_idempotency_records r
            JOIN users u ON u.id=r.actor_id LEFT JOIN api_keys k ON k.id=r.resource_id
            LEFT JOIN customers c ON c.id=CASE WHEN r.action IN ('customer.create','policy.save')
            THEN r.resource_id ELSE k.customer_id END
            WHERE r.action IN ('customer.create','policy.save','console.issue','console.revoke',
            'key.issue') AND (c.id IS NULL OR u.tenant_id IS NULL OR u.tenant_id<>c.tenant_id
            OR (u.customer_id IS NOT NULL AND u.customer_id<>c.id))""",
    }
    checks["orphan_business"] = """SELECT CASE WHEN EXISTS (SELECT 1 FROM tenants
        WHERE legacy_verified AND self_operated AND onboarded) THEN 0 ELSE
        (SELECT count(*) FROM gateway_models) + (SELECT count(*) FROM model_channels)
        + (SELECT count(*) FROM reconciliation_runs)
        + (SELECT count(*) FROM upstream_balance_snapshots) END"""
    checks["finding_mismatch"] = """SELECT count(*) FROM reconciliation_findings f
        LEFT JOIN customers c ON c.id=f.customer_id LEFT JOIN api_keys k ON k.id=f.key_id
        WHERE (f.customer_id IS NOT NULL AND c.id IS NULL)
           OR (f.key_id IS NOT NULL AND (k.id IS NULL OR k.customer_id<>f.customer_id))"""
    if cd:
        checks["unknown_owner"] = """SELECT count(*) FROM customers c JOIN tenants t
            ON t.id=c.tenant_id WHERE NOT t.onboarded OR (t.self_operated AND NOT t.legacy_verified)
            OR (NOT t.self_operated AND t.first_admin_id IS NULL)"""
        for name in (
            "usage_records",
            "balance_holds",
            "ledger_entries",
            "topup_orders",
            "customer_balances",
        ):
            checks["legacy_" + name] = f"""SELECT count(*) FROM {name} x
                JOIN customers c ON x.customer_id=c.id JOIN tenants t ON c.tenant_id=t.id
                WHERE NOT t.legacy_verified"""
            if name == "customer_balances":
                checks["legacy_" + name] += " AND (x.balance_micro<>0 OR x.reserved_micro<>0)"
        checks["unknown_model"] = """SELECT count(*) FROM gateway_models m
            JOIN model_channels c ON m.channel_id=c.id WHERE m.account<>c.account
            OR c.account<>'default' OR c.id<>'moma' OR m.gate_group<>'deepseek-v4.1-flash'"""
    if ef:
        checks["unbound"] = """SELECT count(*) FROM customers x LEFT JOIN purchase_permits p
            ON p.tenant_id=x.tenant_id WHERE p.tenant_id IS NULL"""
        checks["wrong_callback"] = """SELECT count(*) FROM payment_callbacks p
          LEFT JOIN topup_orders o ON p.order_id=o.id
          WHERE p.order_id IS NOT NULL AND p.result IN ('credited','duplicate')
          AND (NOT p.verified OR o.id IS NULL OR o.transaction_id IS NULL
          OR p.transaction_id IS NULL OR p.transaction_id<>o.transaction_id)"""
        checks["wrong_purpose"] = """SELECT count(*) FROM exercise_keys e JOIN api_keys k
            ON k.id=e.key_id WHERE k.customer_id<>e.customer_id OR k.tenant_id<>e.tenant_id"""
        checks["unmatched_orders"] = """SELECT count(*) FROM topup_orders o
          LEFT JOIN mock_payment_transactions tx ON tx.order_id=o.id
          LEFT JOIN ledger_entries l ON l.topup_order_id=o.id WHERE tx.order_id IS NULL
          OR (o.status='paid' AND (l.id IS NULL OR l.amount_micro<>o.amount_micro
          OR tx.status<>'paid' OR o.transaction_id<>tx.transaction_id))
          OR (o.status<>'paid' AND (l.id IS NOT NULL OR tx.status='paid'))"""
    for label, sql in checks.items():
        risks[label] = db.scalar(text(sql))
    if db.dialect.name == "postgresql":
        actual = set(
            db.execute(
                text("""SELECT c.relname,t.tgname FROM pg_trigger t
            JOIN pg_class c ON t.tgrelid=c.oid WHERE c.relnamespace='public'::regnamespace
            AND t.tgenabled IN ('O','A') AND NOT t.tgisinternal""")
            )
        )
    else:
        actual = {
            (t, name.removesuffix("_" + t))
            for t, name in db.exec_driver_sql(
                "SELECT tbl_name,name FROM sqlite_master WHERE type='trigger'"
            )
        }
    required = {(t, "mt_guard") for t in ("customers", "users", "tenants", "user_invitations")}
    required |= {(t, "mt_insert") for t in ("customers", "users", "user_invitations")}
    if cd:
        for name in (
            "api_keys",
            "customer_policies",
            "customer_balances",
            "balance_holds",
            "usage_records",
            "topup_orders",
            "ledger_entries",
        ):
            for action in ("insert", "update"):
                if action == "update" and name == "ledger_entries":
                    continue
                trigger = f"mtb_{action}"
                if db.dialect.name == "postgresql":
                    trigger += "_" + name
                required.add((name, trigger))
    if ef:
        for table in (
            "purchase_permits",
            "credential_refs",
            "purchase_bindings",
            "tenant_directories",
            "tenant_models",
            "tenant_prices",
            "exercise_grants",
            "exercise_keys",
        ):
            for action in ("insert", "update", "delete"):
                if (
                    action == "delete"
                    and table != "tenant_prices"
                    and (db.dialect.name != "postgresql" or table == "tenant_directories")
                ):
                    continue
                required.add((table, f"cd_{table}_{action}"))
    risks["missing_identity_guards"] = len(required - actual)
    digest = journal_digest(args.journal)
    pending, damaged = SettlementJournal(args.journal).load(inspect_only=True)
    if digest != journal_digest(args.journal):
        raise ValueError
    report.update(
        source=source,
        environment=args.environment,
        cutover_authorized=False,
        journal_digest=digest,
        journal=dict(pending=len(pending), damaged=len(damaged)),
    )
    report["blocked"] = bool(
        blocked(report)
        or pending
        or damaged
        or risks["missing_identity_guards"]
        or any(risks[k] for k in checks)
    )
    report["snapshot"] = fingerprint(report)
    return report


def migrate(db, args, approval):
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("SET LOCAL search_path TO public")
        db.exec_driver_sql("SELECT pg_advisory_xact_lock(80611)")
    else:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    approval.validate_window()
    revision = db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    if revision == "0011":
        details = db.execute(
            select(AuditEvent.details).where(
                AuditEvent.identity_scope == "platform", AuditEvent.action == "mt.b.apply"
            )
        ).scalar_one()
        if details.get("digest") != args.approved_digest:
            raise ValueError
        return "already_applied"
    if revision != "0010":
        raise ValueError
    if db.dialect.name == "postgresql":
        db.exec_driver_sql("LOCK TABLE " + ",".join(sorted(TABLES)) + " IN ACCESS EXCLUSIVE MODE")
    report = inventory(db, args, approval.source)
    if report["blocked"] or report["snapshot"] != approval.snapshot:
        raise ValueError
    actual = set(db.execute(select(Customer.id, Customer.tenant_id)))
    expected = {(cid, approval.tenant_id) for cid in approval.customers}
    if actual != expected or len(expected) != len(approval.customers):
        raise ValueError
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes.update(
        configure_logging=False, connection=db, verify_mt_b=lambda conn: conn is db
    )
    command.upgrade(config, "0011")
    after = scan_tables(db, "0011", TABLES, original_b=True)
    for name in ("api_keys", "customer_policies"):
        after["tables"][name]["index_count"] -= 1
    if (
        after["tables"] != report["tables"]
        or blocked(after)
        or journal_digest(args.journal) != report["journal_digest"]
    ):
        raise ValueError
    approval.validate_window()
    now = utcnow()
    db.execute(
        update(UserSession)
        .where(UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason="mt_b_cutover")
    )
    db.execute(
        update(UserInvitation)
        .where(UserInvitation.revoked_at.is_(None), UserInvitation.used_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        AuditEvent.__table__.insert().values(
            id=uuid4(),
            identity_scope="platform",
            operator=args.operator,
            action="mt.b.apply",
            object_type="migration",
            object_id="0011",
            details=dict(digest=args.approved_digest, snapshot=approval.snapshot),
        )
    )
    return "applied"


async def execute(args, database_url):
    try:
        url = replica(database_url or os.environ["MT_REPLICA_URL"], args.environment)
        source = source_id(url)
        if args.group == "mt-b-preflight":
            engine = create_async_engine(url, hide_parameters=True)
            try:
                async with engine.connect() as conn:
                    await read_only(conn)
                    report = await conn.run_sync(inventory, args, source)
            finally:
                await engine.dispose()
            print(json.dumps(report, sort_keys=True))
            return 2 if report["blocked"] else 0
        raw = args.manifest.read_bytes()
        if hashlib.sha256(raw).hexdigest() != args.approved_digest:
            raise ValueError
        approval = Approval.model_validate(
            json.loads(raw.decode(), object_pairs_hook=unique_fields)
        )
        if approval.source != source or approval.environment != args.environment:
            raise ValueError
        approval.validate_window()
        if url.drivername == "sqlite+aiosqlite":
            url = url.update_query_dict({"mode": "rw"})
        engine = create_async_engine(url, hide_parameters=True)
        try:
            async with engine.begin() as conn:
                result = await conn.run_sync(migrate, args, approval)
        finally:
            await engine.dispose()
        print(result)
        return 0
    except Exception:
        print("MT-B 未确认成功，请核对副本、审批、水位及回执", file=sys.stderr)
        return 1
