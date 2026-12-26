"""Read-only admin queries. Keep pagination and reporting aggregates in SQL."""

from contextlib import suppress
from datetime import datetime
from uuid import UUID

from sqlalchemy import Date, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from app.core.tenancy import business_scope
from app.db.models import (
    CUSTOMER_ACTIVE,
    KEY_ACTIVE,
    KEY_REVOKED,
    LEDGER_CHARGE,
    LEDGER_REVERSAL,
    USAGE_ESTIMATED,
    USAGE_NONE,
    ApiKey,
    Customer,
    CustomerBalance,
    LedgerEntry,
    UsageRecord,
)


def legacy_enterprises():
    return select(Customer.id).where(Customer.tenant_id.in_(business_scope()))


def customers(owner: UUID, *, funds: bool = True):
    if not owner:
        raise ValueError("missing scope")
    if not funds:
        return (
            select(Customer)
            .where(Customer.tenant_id == owner)
            .order_by(Customer.created_at.desc(), Customer.id)
        )
    return (
        select(Customer, CustomerBalance)
        .outerjoin(CustomerBalance)
        .where(Customer.tenant_id == owner)
        .order_by(Customer.created_at.desc(), Customer.id)
    )


def keys(owner: UUID, customer_id: UUID | None):
    query = (
        select(ApiKey, Customer.name, Customer.status)
        .options(defer(ApiKey.key_hash, raiseload=True))
        .join(
            Customer, (Customer.id == ApiKey.customer_id) & (Customer.tenant_id == ApiKey.tenant_id)
        )
        .where(Customer.tenant_id == owner)
        .order_by(ApiKey.created_at.desc(), ApiKey.id)
    )
    if customer_id is not None:
        query = query.where(ApiKey.customer_id == customer_id)
    return query


async def page_rows(
    db: AsyncSession, query, entity, q: str, status: str, page: int, page_size: int
):
    if value := q.strip():
        match = entity.name.icontains(value, autoescape=True)
        with suppress(ValueError):
            match = or_(match, entity.id == UUID(value))
        query = query.where(match)
    if status:
        query = query.where(entity.status == status)
    total = await db.scalar(query.order_by(None).with_only_columns(func.count(entity.id)))
    rows = await db.execute(query.limit(page_size).offset((page - 1) * page_size))
    return total, rows.all()


async def inventory(db: AsyncSession, owner: UUID, include_keys: bool) -> dict:
    count = func.count()
    total, enabled = (
        await db.execute(
            select(count, count.filter(Customer.status == CUSTOMER_ACTIVE)).where(
                Customer.tenant_id == owner
            )
        )
    ).one()
    result = {"customer_count": total, "enabled_customers": enabled}
    if include_keys:
        active, revoked = (
            await db.execute(
                select(
                    count.filter(ApiKey.status == KEY_ACTIVE),
                    count.filter(ApiKey.status == KEY_REVOKED),
                ).where(ApiKey.tenant_id == owner)
            )
        ).one()
        result.update(key_count=active, revoked_key_count=revoked)
    return result


async def daily_usage(
    db: AsyncSession, start: datetime, end: datetime, customer_id: UUID | None, key_id: UUID | None
):
    u = UsageRecord
    if db.get_bind().dialect.name == "sqlite":
        # Drop fractions before date(): SQLite rounds 15:59:59.999999 up to 16:00.
        day = func.date(func.substr(u.started_at, 1, 19), "+8 hours")
    else:
        day = cast(func.timezone("Asia/Shanghai", u.started_at), Date)
    count = func.count()
    query = (
        select(
            day.label("day"),
            count.label("requests"),
            count.filter(u.outcome == "completed").label("completed"),
            count.filter(u.usage_source == USAGE_ESTIMATED).label("estimated"),
            count.filter(u.usage_source == USAGE_NONE).label("missing"),
            func.sum(u.prompt_tokens).label("prompt_tokens"),
            func.sum(u.completion_tokens).label("completion_tokens"),
            func.sum(u.cached_tokens).label("cached_tokens"),
            func.coalesce(func.sum(u.reasoning_tokens), 0).label("reasoning_tokens"),
        )
        .where(u.customer_id.in_(legacy_enterprises()), u.started_at >= start, u.started_at < end)
        .group_by(day)
    )
    if customer_id is not None:
        query = query.where(u.customer_id == customer_id)
    if key_id is not None:
        query = query.where(u.key_id == key_id)
    return (await db.execute(query)).mappings().all()


async def active_customers(db: AsyncSession, start: datetime, end: datetime):
    u = UsageRecord
    return await db.scalar(
        select(func.count(u.customer_id.distinct())).where(
            u.customer_id.in_(legacy_enterprises()),
            u.started_at >= start,
            u.started_at < end,
            u.outcome == "completed",
        )
    )


async def consumption(db: AsyncSession, start: datetime, end: datetime, customer_id: UUID | None):
    """Stage 7 posting basis; the original charge can be outside this interval."""
    entry, original = LedgerEntry, aliased(LedgerEntry)
    charge = entry.entry_type == LEDGER_CHARGE
    reversal = and_(entry.entry_type == LEDGER_REVERSAL, original.entry_type == LEDGER_CHARGE)
    query = (
        select(
            func.sum(entry.amount_micro).filter(charge),
            func.sum(entry.amount_micro).filter(reversal),
        )
        .outerjoin(
            original,
            and_(entry.reverses_entry_id == original.id, original.customer_id == entry.customer_id),
        )
        .where(
            entry.customer_id.in_(legacy_enterprises()),
            entry.created_at >= start,
            entry.created_at < end,
            charge | reversal,
        )
    )
    if customer_id is not None:
        query = query.where(entry.customer_id == customer_id)
    charges, reversals = (await db.execute(query)).one()
    return -int(charges or 0), int(reversals or 0)
