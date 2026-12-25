"""Shared reporting basis for admin, customer and key summaries."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import GatewayError
from app.core.margin import BEIJING, MarginReport, UsageTotals, utc
from app.db import admin_queries as queries
from app.db.models import Customer, CustomerBalance, utcnow
from app.db.repo import BalanceView


@dataclass(frozen=True)
class Period:
    first: date
    last: date
    start: datetime
    end: datetime
    as_of: datetime

    @classmethod
    def resolve(cls, first: date | None, last: date | None):
        now = utcnow()
        last = last or now.astimezone(BEIJING).date()
        first = first or last
        if first.year == 1 or last == date.max or not 0 <= (last - first).days < 90:
            raise GatewayError(
                400, "日期区间应为 1 至 90 天", "invalid_request_error", "invalid_range"
            )
        return cls(
            first,
            last,
            datetime.combine(first, time.min, BEIJING).astimezone(UTC),
            datetime.combine(last + timedelta(days=1), time.min, BEIJING).astimezone(UTC),
            now,
        )


def yuan(micro: int) -> str:
    return f"{Decimal(micro) / 1_000_000:.6f}"


def customer_item(customer: Customer, account: CustomerBalance | None) -> dict:
    if account is None:
        raise GatewayError(500, "余额账户不可用", "server_error", "account_unavailable")
    view = BalanceView(customer.id, account.balance_micro, account.reserved_micro)
    return {
        "id": customer.id,
        "name": customer.name,
        "status": customer.status,
        "created_at": utc(customer.created_at),
        "balance": yuan(view.balance_micro),
        "reserved": yuan(view.reserved_micro),
        "available": yuan(view.available_micro),
    }


async def summary(
    db: AsyncSession, period: Period, *, customer_id: UUID | None = None, key_id: UUID | None = None
) -> dict:
    rows = await queries.daily_usage(db, period.start, period.end, customer_id, key_id)
    daily = {str(row["day"]): row for row in rows}
    metrics = (
        "requests",
        "completed",
        "estimated",
        "missing",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "reasoning_tokens",
    )
    result = {field: sum(int(row[field]) for row in rows) for field in metrics}
    trend = []
    for offset in range((period.last - period.first).days + 1):
        day = (period.first + timedelta(days=offset)).isoformat()
        row = daily.get(day)
        tokens = 0
        if row:
            tokens = (
                None
                if row["requests"] == row["missing"]
                else int(row["prompt_tokens"]) + int(row["completion_tokens"])
            )
        trend.append(
            {
                "date": day,
                "requests": row["requests"] if row else 0,
                "tokens": tokens,
            }
        )
    result.update(
        {
            "from": period.first,
            "to": period.last,
            "timezone": BEIJING.key,
            "as_of": period.as_of,
            "trend": trend,
        }
    )
    if key_id is None:
        charged, reversed_micro = await queries.consumption(
            db, period.start, period.end, customer_id
        )
        report = MarginReport(UsageTotals(), charged_micro=charged, reversed_micro=reversed_micro)
        result["net"] = f"{report.net:.6f}"
    return result


async def overview(db: AsyncSession, period: Period, *, owner: UUID, include_keys: bool) -> dict:
    result = await summary(db, period)
    result["active_customers"] = await queries.active_customers(db, period.start, period.end)
    result.update(await queries.inventory(db, owner, include_keys))
    recent = await db.execute(queries.customers(owner).limit(5))
    result["recent_customers"] = [customer_item(*row) for row in recent]
    return result
