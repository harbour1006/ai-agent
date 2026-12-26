"""Explicit local scope. Never use a tenant supplied through an HTTP request."""

import os
import sys
from uuid import UUID

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core import tenancy
from app.db.models import Customer, LedgerEntry, OperatingScope, Tenant
from app.db.repo import BalanceRepository, NotFoundError
from app.db.session import create_engine, create_session_factory


async def dispatch(args, database_url):
    from scripts.gwctl import beijing_day_range, run_balance

    raw = database_url or os.environ.get("DATABASE_URL")
    if not raw or not tenancy.isolated(make_url(raw)):
        return 1
    engine = create_engine(raw)
    sessions = create_session_factory(engine)
    token = tenancy.operating_owner.set(None)
    try:
        async with sessions() as db:
            if not await db.run_sync(
                lambda s: inspect(s.connection()).has_table("operating_scopes")
            ) or not await db.scalar(select(OperatingScope.tenant_id).limit(1)):
                return 1 if args.inventory else None
            if await db.scalar(text("SELECT version_num FROM alembic_version")) != "0015":
                return 1
            from pathlib import Path

            if not Path(make_url(raw).database).stem.endswith("_test"):
                return 1
            if args.inventory:
                if (
                    args.target_tenant
                    or args.group != "balance"
                    or args.action != "verify"
                    or os.environ.get("MT_EF_INVENTORY") != "1"
                ):
                    return 1
                problems = await BalanceRepository(sessions).verify()
                print(f"inventory mismatches={len(problems)}")
                return int(bool(problems))
            owner = UUID(os.environ["MT_EF_TENANT_ID"])
            if not await db.scalar(
                tenancy.tenant_scope(owner).where(Tenant.code == args.target_tenant)
            ):
                return 1
            tenancy.operating_owner.set(owner)
            cid = getattr(args, "customer", None)
            if cid and not await db.scalar(
                select(Customer.id).where(Customer.id == cid, Customer.tenant_id == owner)
            ):
                return 1
            if (
                args.group == "ledger"
                and args.action == "reverse"
                and not await db.scalar(
                    select(LedgerEntry.id)
                    .join(Customer)
                    .where(Customer.tenant_id == owner, LedgerEntry.id == args.entry_id)
                )
            ):
                return 1
        if args.group in ("balance", "ledger"):
            return await run_balance(args, BalanceRepository(sessions, owners={owner}))
        if args.group in ("report", "upstream", "reconcile"):
            from scripts.operations import run_operation

            if args.group == "reconcile" and args.action == "run" and not args.confirm_source:
                return 1
            return await run_operation(args, raw)
        if args.group == "audit":
            from app.core.audit import list_audit

            async with sessions() as db:
                events = await list_audit(
                    db,
                    operator=args.operator,
                    object_type=args.object_type,
                    object_id=args.object_id,
                )
            for event in events:
                from app.core.margin import BEIJING, utc

                day = utc(event.created_at).astimezone(BEIJING).date()
                if args.date_from and day < args.date_from or args.date_to and day > args.date_to:
                    continue
                print(event.id, event.action, event.result)
            return 0
        if args.group == "payments":
            from app.core.payment_report import reconcile_payments

            async with sessions() as db:
                report = await reconcile_payments(
                    db, *beijing_day_range(args.date_from, args.date_to)
                )
            print(f"orders={report.orders.count} differences={len(report.differences)}")
            return int(bool(report.differences))
        return 1
    except (KeyError, ValueError, NotFoundError, SQLAlchemyError, OverflowError):
        print("范围或资金操作未确认", file=sys.stderr)
        return 1
    finally:
        tenancy.operating_owner.reset(token)
        await engine.dispose()
