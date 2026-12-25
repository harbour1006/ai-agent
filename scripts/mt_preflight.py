"""Offline inventory of a stopped 0009 copy. Never authorize a cutover from this report."""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import URL, MetaData, and_, func, inspect, select, text, tuple_
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.core.journal import SettlementJournal

# Freeze the source contract independently of future ORM revisions.
SOURCE = frozenset(
    [
        "customers",
        "users",
        "user_sessions",
        "user_invitations",
        "admin_idempotency_records",
        "customer_policies",
        "api_keys",
        "model_channels",
        "model_gate_groups",
        "gateway_models",
        "model_price_versions",
        "usage_records",
        "customer_balances",
        "balance_holds",
        "ledger_entries",
        "topup_orders",
        "mock_payment_transactions",
        "payment_callbacks",
        "reconciliation_runs",
        "reconciliation_findings",
        "upstream_balance_snapshots",
        "audit_events",
    ]
)
TRIGGERS = {
    ("ledger_entries", "ledger_entries_append_only"),
    ("audit_events", "audit_events_append_only"),
    ("payment_callbacks", "payment_callbacks_append_only"),
    ("model_price_versions", "prices_append_only"),
}


def replica(raw: str, environment: str) -> URL:
    url = make_url(raw)
    if url.query or not url.database:
        raise ValueError
    if url.drivername == "sqlite+aiosqlite" and not url.host:
        path = Path(url.database).resolve(strict=True)
        if path.is_file() and path.stem.endswith("_" + environment):
            return URL.create(
                url.drivername,
                database="file:" + quote(str(path)),
                query={"mode": "ro", "uri": "true"},
            )
    if (
        url.drivername == "postgresql+asyncpg"
        and url.host in ("127.0.0.1", "::1")
        and url.database.endswith("_" + environment)
    ):
        return url
    raise ValueError


async def read_only(conn: AsyncConnection) -> None:
    pg = conn.dialect.name == "postgresql"
    if pg:
        await conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        await conn.exec_driver_sql("SET LOCAL search_path TO public")
    else:
        await conn.exec_driver_sql("PRAGMA query_only = ON")
        await conn.exec_driver_sql("BEGIN")


async def inventory(conn: AsyncConnection) -> dict:
    await read_only(conn)
    return await conn.run_sync(snapshot)


def snapshot(conn) -> dict:
    return scan_tables(conn, "0009", SOURCE)


def scan_tables(conn, revision, source, *, original_b=False):
    pg = conn.dialect.name == "postgresql"
    if (conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all() != [
        revision
    ]:
        raise ValueError
    names = set(inspect(conn).get_table_names())
    if names != source | {"alembic_version"}:
        raise ValueError
    metadata = MetaData()
    metadata.reflect(conn, only=sorted(source))
    tables = metadata.tables
    result = {}
    for name in sorted(source):
        table = tables[name]
        pk = list(table.primary_key.columns)
        if not pk:
            raise ValueError
        keys = hashlib.sha256()
        fields = hashlib.sha256()
        count = 0
        # Keyset pages avoid server-side cursors holding a relation open across DDL.
        columns = list(table.columns)
        if original_b and name in ("api_keys", "customer_policies"):
            columns.remove(table.c.tenant_id)
        page = select(*columns).order_by(*pk).limit(500)
        query = page
        while rows := conn.execute(query).mappings().all():
            query = page.where(tuple_(*pk) > tuple_(*(rows[-1][c] for c in pk)))
            for row in rows:
                count += 1
                keys.update(json.dumps([row[c] for c in pk], default=str).encode() + b"\n")
                fields.update(json.dumps(dict(row), sort_keys=True, default=str).encode() + b"\n")
        orphaned = 0
        for fk in table.foreign_key_constraints:
            parent = fk.referred_table.alias()
            present = and_(*(e.parent.is_not(None) for e in fk.elements))
            matched = and_(*(parent.c[e.column.name] == e.parent for e in fk.elements))
            orphaned += conn.scalar(
                select(func.count())
                .select_from(table)
                .where(
                    present, ~select(1).select_from(parent).where(matched).correlate(table).exists()
                )
            )
        result[name] = dict(
            rows=count,
            ids=keys.hexdigest(),
            contents=fields.hexdigest(),
            orphan_references=orphaned,
            index_count=len(table.indexes),
        )
    # Fixed labels only: never print free-form fields from the source database.
    for name in (
        "customers",
        "users",
        "api_keys",
        "balance_holds",
        "topup_orders",
        "mock_payment_transactions",
    ):
        table = tables[name]
        cols = [table.c.status]
        if name == "users":
            cols.insert(0, table.c.role)
        groups = conn.execute(select(*cols, func.count()).group_by(*cols).order_by(*cols))
        labels = {
            "active",
            "disabled",
            "invited",
            "reset_required",
            "customer",
            "super_admin",
            "operator",
            "finance",
            "revoked",
            "held",
            "settled",
            "released",
            "pending",
            "paid",
            "closed",
        }
        result[name]["groups"] = [
            [*(label if label in labels else "unknown" for label in row[:-1]), row[-1]]
            for row in groups
        ]
    users = tables["users"].c
    links = tables["user_invitations"].c
    sessions = tables["user_sessions"].c
    other = tables["users"].alias().c
    risks = {
        "unmapped_users": result["users"]["rows"],
        "unmapped_customers": result["customers"]["rows"],
        "customer_members": conn.scalar(
            select(func.count(users.id)).where(users.customer_id.is_not(None))
        ),
        "login_collisions": conn.scalar(
            select(func.count(users.id)).where(users.username_normalized == other.email_normalized)
        ),
        "unrevoked_sessions": conn.scalar(
            select(func.count(sessions.id)).where(sessions.revoked_at.is_(None))
        ),
        "unused_links": conn.scalar(
            select(func.count(links.id)).where(links.used_at.is_(None), links.revoked_at.is_(None))
        ),
    }
    # Aggregate separately: joining holds directly to ledger rows multiplies amounts.
    checks = conn.execute(
        text("""
        WITH charges AS (SELECT customer_id, sum(amount_micro) AS total
                         FROM ledger_entries GROUP BY customer_id),
             held AS (SELECT customer_id, sum(amount_micro) AS total
                      FROM balance_holds WHERE status='held' GROUP BY customer_id)
        SELECT count(*) FROM customers c
        LEFT JOIN customer_balances b ON b.customer_id=c.id
        LEFT JOIN charges l ON l.customer_id=c.id
        LEFT JOIN held h ON h.customer_id=c.id
        WHERE b.customer_id IS NULL OR b.balance_micro <> coalesce(l.total,0)
              OR b.reserved_micro <> coalesce(h.total,0)
    """)
    )
    risks["inconsistent_accounts"] = checks.scalar_one()
    for name in ("usage_records", "topup_orders"):
        child = tables[name].c
        key = tables["api_keys"].c
        risks[name + "_key_mismatch"] = conn.scalar(
            select(func.count()).where(child.key_id == key.id, child.customer_id != key.customer_id)
        )
    # A stale held balance cannot safely be auto-released at the first gateway boot.
    risks["held_requests"] = conn.scalar(
        select(func.count())
        .select_from(tables["balance_holds"])
        .where(tables["balance_holds"].c.status == "held")
    )
    risks["pending_orders"] = conn.scalar(
        select(func.count())
        .select_from(tables["topup_orders"])
        .where(tables["topup_orders"].c.status == "pending")
    )
    risks["cross_customer_links"] = conn.scalar(
        text("""
        SELECT count(*) FROM ledger_entries l
        LEFT JOIN ledger_entries original ON l.reverses_entry_id=original.id
        LEFT JOIN topup_orders o ON l.topup_order_id=o.id
        LEFT JOIN usage_records u ON l.request_id=u.request_id
        WHERE l.customer_id<>original.customer_id OR l.customer_id<>o.customer_id
           OR l.customer_id<>u.customer_id
    """)
    )
    if pg:
        enabled = conn.execute(
            text("""SELECT c.relname,t.tgname FROM pg_trigger t
            JOIN pg_class c ON t.tgrelid=c.oid WHERE c.relnamespace='public'::regnamespace
            AND t.tgenabled IN ('O','A') AND (t.tgtype & 24)=24 AND NOT t.tgisinternal""")
        )
        risks["missing_append_triggers"] = len(TRIGGERS - set(enabled))
    return dict(revision=revision, backend=conn.dialect.name, tables=result, risks=risks)


async def run_preflight(args: argparse.Namespace, database_url: str | None) -> int:
    try:
        url = replica(database_url or os.environ["MT_REPLICA_URL"], args.environment)
        engine = create_async_engine(url, hide_parameters=True)
        try:
            async with engine.connect() as conn:
                report = await inventory(conn)
        finally:
            await engine.dispose()
        try:
            pending, damaged = await asyncio.to_thread(
                SettlementJournal(args.journal).load, inspect_only=True
            )
            report["journal"] = dict(pending=len(pending), damaged=len(damaged))
        except OSError:
            report["journal"] = None
        report.update(
            environment=args.environment,
            cutover_authorized=False,
            source=source_id(url),
            journal_digest=journal_digest(args.journal) if report["journal"] else None,
        )
        report["snapshot"] = fingerprint(report)
        print(json.dumps(report, sort_keys=True))
        if blocked(report):
            return 2
        return 0 if report["journal"] == {"pending": 0, "damaged": 0} else 2
    except Exception:
        # Never interpolate a driver error, connection URL or a journal record.
        print("预检失败：请核对隔离副本、只读权限与 0009 结构", file=sys.stderr)
        return 1


def blocked(report):
    conflicts = any(
        report["risks"].get(k)
        for k in (
            "missing_append_triggers",
            "login_collisions",
            "inconsistent_accounts",
            "held_requests",
            "cross_customer_links",
            "usage_records_key_mismatch",
            "topup_orders_key_mismatch",
        )
    )
    return conflicts or any(t["orphan_references"] for t in report["tables"].values())


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def source_id(url):
    return fingerprint([url.drivername, url.host, url.port, url.database])


def journal_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
