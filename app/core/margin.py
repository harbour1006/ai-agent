"""Historical usage and ledger reports. One isolated database per environment."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core import report_scope
from app.core.billing import to_micro
from app.db.models import (
    LEDGER_CHARGE,
    LEDGER_REVERSAL,
    USAGE_ESTIMATED,
    USAGE_NONE,
    LedgerEntry,
    UsageRecord,
)

BEIJING = ZoneInfo("Asia/Shanghai")


def utc(value: datetime) -> datetime:
    # SQLite drops tzinfo on read; stored timestamps are UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass
class UsageTotals:
    requests: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    estimated: int = 0
    pending_review: int = 0
    unsettled: int = 0
    unverified: int = 0
    missing_cost: int = 0
    known_cost: Decimal = Decimal(0)


async def usage_totals(
    session: AsyncSession,
    start: datetime | None,
    end: datetime,
    *,
    customer: UUID | None = None,
    model: str | None = None,
    billing_effective_at: datetime | None = None,
    procurement=False,
) -> UsageTotals:
    u, charge = UsageRecord, LedgerEntry
    query = (
        select(
            u.started_at,
            u.prompt_tokens,
            u.cached_tokens,
            u.completion_tokens,
            u.usage_source,
            u.needs_reconcile,
            u.cost_amount,
            u.amount,
            charge.id,
        )
        .outerjoin(
            charge,
            and_(
                charge.request_id == u.request_id,
                charge.customer_id == u.customer_id,
                charge.entry_type == LEDGER_CHARGE,
            ),
        )
        .where(*report_scope.companies(u.customer_id), u.started_at < end)
    )
    if procurement:
        query = query.where(*report_scope.requests(u.request_id))
    if start is not None:
        query = query.where(u.started_at >= start)
    if customer is not None:
        query = query.where(u.customer_id == customer)
    if model is not None:
        query = query.where(u.model == model)
    totals = UsageTotals()
    # Stream individual NUMERICs: SQLite SUM would do floating point arithmetic.
    async for row in await session.stream(query.execution_options(yield_per=1000)):
        totals.requests += 1
        totals.prompt_tokens += row.prompt_tokens
        totals.cached_tokens += row.cached_tokens
        totals.completion_tokens += row.completion_tokens
        totals.estimated += row.usage_source == USAGE_ESTIMATED
        # Metering stores a zero placeholder when usage is unavailable on interrupted calls.
        missing = row.cost_amount is None or (
            row.usage_source == USAGE_NONE and row.needs_reconcile
        )
        if missing:
            totals.missing_cost += 1
        else:
            totals.known_cost += row.cost_amount
        unsettled = False
        if to_micro(row.amount) > 0 and row.id is None:
            if billing_effective_at is None or utc(row.started_at) < billing_effective_at:
                totals.unverified += 1
            else:
                unsettled = True
                totals.unsettled += 1
        totals.pending_review += row.needs_reconcile or missing or unsettled
    return totals


@dataclass
class MarginReport:
    usage: UsageTotals
    charged_micro: int = 0
    reversed_micro: int = 0
    cross_day_charges: int = 0
    cross_day_reversals: int = 0
    unmatched_entries: int = 0

    @property
    def net(self) -> Decimal:
        return Decimal(self.charged_micro - self.reversed_micro) / 1_000_000

    @property
    def profit(self) -> Decimal | None:
        if self.usage.missing_cost or self.unmatched_entries:
            return None
        return self.net - self.usage.known_cost

    @property
    def rate(self) -> Decimal | None:
        if self.net <= 0 or self.profit is None:
            return None
        return self.profit / self.net * 100


async def margin_report(
    session: AsyncSession,
    start: datetime,
    end: datetime,
    *,
    customer: UUID | None = None,
    model: str | None = None,
    billing_effective_at: datetime | None = None,
) -> MarginReport:
    totals = await usage_totals(
        session,
        start,
        end,
        customer=customer,
        model=model,
        billing_effective_at=billing_effective_at,
    )
    report = MarginReport(totals)
    entry, original, u = LedgerEntry, aliased(LedgerEntry), UsageRecord
    # Only a reversal of an actual consumption charge is revenue-related.
    query = (
        select(entry.entry_type, entry.amount_micro, entry.created_at, u.started_at)
        .outerjoin(
            original,
            and_(entry.reverses_entry_id == original.id, original.customer_id == entry.customer_id),
        )
        .outerjoin(
            u,
            and_(
                u.request_id == func.coalesce(original.request_id, entry.request_id),
                u.customer_id == entry.customer_id,
            ),
        )
        .where(
            *report_scope.companies(entry.customer_id),
            entry.created_at >= start,
            entry.created_at < end,
            (entry.entry_type == LEDGER_CHARGE)
            | and_(entry.entry_type == LEDGER_REVERSAL, original.entry_type == LEDGER_CHARGE),
        )
    )
    if customer is not None:
        query = query.where(entry.customer_id == customer)
    if model is not None:
        query = query.where(u.model == model)
    async for row in await session.stream(query.execution_options(yield_per=1000)):
        cross_day = False
        if row.started_at is None:
            report.unmatched_entries += 1
        else:
            cross_day = (
                utc(row.started_at).astimezone(BEIJING).date()
                != utc(row.created_at).astimezone(BEIJING).date()
            )
        if row.entry_type == LEDGER_CHARGE:
            report.charged_micro -= row.amount_micro
            report.cross_day_charges += cross_day
        else:
            report.reversed_micro += row.amount_micro
            report.cross_day_reversals += cross_day
    return report
