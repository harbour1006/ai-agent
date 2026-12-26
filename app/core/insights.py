"""Read-only 8E projections: usage, operations reports, reconciliation and audits."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config import Settings
from app.core.errors import GatewayError
from app.core.margin import BEIJING, margin_report, utc
from app.core.tenancy import business_scope
from app.db.admin_queries import legacy_enterprises
from app.db.models import (
    LEDGER_CHARGE,
    LEDGER_REVERSAL,
    USAGE_ESTIMATED,
    USAGE_NONE,
    ApiKey,
    AuditEvent,
    Customer,
    LedgerEntry,
    UsageRecord,
)

FINANCIAL_AUDIT_ACTIONS = frozenset(
    {
        "balance.credit",
        "balance.debit",
        "ledger.reverse",
        "topup.create",
        "topup.credit",
        "reconcile.run",
        "reconcile.reuse",
        "reconcile.review",
        "upstream.snapshot",
        "catalog.prices",
        "catalog.restore",
        "models.import",
    }
)

RECONCILE_SUMMARY_KEYS = frozenset(
    {
        "environment",
        "matched_count",
        "paired_count",
        "adjacent_count",
        "estimated_count",
        "not_forwarded_count",
        "totals",
        "unattributed",
        "issues",
        "billing_effective_at",
        "charge_coverage",
        "payment_differences",
        "review_count",
        "error_count",
        "reason",
    }
)


@dataclass
class Range:
    start_date: date
    end_date: date
    start: datetime
    end: datetime


def resolve_range(date_from: date | None, date_to: date | None, *, default_days: int = 7) -> Range:
    today = datetime.now(BEIJING).date()
    end = date_to or today
    start = date_from or (end - timedelta(days=default_days - 1))
    if start == date.min or end == date.max or end < start or (end - start).days >= 90:
        raise GatewayError(400, "日期范围应为 1 至 90 天", "invalid_request_error", "invalid_date")
    return Range(
        start,
        end,
        datetime.combine(start, time.min, BEIJING).astimezone(UTC),
        datetime.combine(end + timedelta(days=1), time.min, BEIJING).astimezone(UTC),
    )


def financial(actor) -> bool:
    return actor.role in ("super_admin", "finance")


def can_see_keys(actor) -> bool:
    return actor.role in ("super_admin", "operator")


def can_see_request_ids(actor) -> bool:
    return actor.role in ("super_admin", "finance")


def dstr(value) -> str | None:
    if value is None:
        return None
    return utc(value).isoformat()


def money8(value: Decimal | None) -> str | None:
    return None if value is None else f"{Decimal(value):.8f}"


def amount6(value: int | Decimal) -> str:
    return format(Decimal(value).scaleb(-6), ".6f")


def web_environment(settings: Settings) -> str:
    name = make_url(settings.database_url.get_secret_value()).database or ""
    if name in ("gateway_demo", "gateway_demo.sqlite3") or name.endswith(
        ("_test", "_test.sqlite3")
    ):
        return "demo"
    if settings.mock_payment_enabled:
        raise ValueError("expected demo database")
    return "business"


def operations_settings(settings: Settings) -> SimpleNamespace:
    return SimpleNamespace(
        environment=web_environment(settings),
        billing_effective_at=getattr(settings, "billing_effective_at", None),
        mock_payment_enabled=settings.mock_payment_enabled,
        alert_webhook_url=settings.alert_webhook_url,
    )


class Filters:
    def __init__(
        self,
        *,
        range_: Range,
        customer_id: UUID | None = None,
        key_id: UUID | None = None,
        model: str | None = None,
        outcome: str | None = None,
        usage_source: str | None = None,
        estimated: bool | None = None,
        needs_reconcile: bool | None = None,
        request_id: str | None = None,
    ) -> None:
        self.range = range_
        self.customer_id = customer_id
        self.key_id = key_id
        self.model = model
        self.outcome = outcome
        self.usage_source = usage_source
        self.estimated = estimated
        self.needs_reconcile = needs_reconcile
        self.request_id = request_id

    def apply(self, query, u=UsageRecord):
        query = query.where(
            u.customer_id.in_(legacy_enterprises().correlate(None)),
            u.started_at >= self.range.start,
            u.started_at < self.range.end,
        )
        for column, value in (
            (u.customer_id, self.customer_id),
            (u.key_id, self.key_id),
            (u.model, self.model),
            (u.outcome, self.outcome),
            (u.usage_source, self.usage_source),
            (u.needs_reconcile, self.needs_reconcile),
            (u.request_id, self.request_id),
        ):
            if value is not None:
                query = query.where(column == value)
        if self.estimated is not None:
            query = query.where(
                (u.usage_source == USAGE_ESTIMATED)
                if self.estimated
                else (u.usage_source != USAGE_ESTIMATED)
            )
        return query


def check_usage_filters(actor, *, key_id: UUID | None, request_id: str | None) -> None:
    if key_id is not None and not can_see_keys(actor):
        raise GatewayError(403, "无权查看 Key 维度", "permission_error", "forbidden")
    if request_id is not None and not can_see_request_ids(actor):
        raise GatewayError(403, "无权查看请求标识", "permission_error", "forbidden")


def usage_item(row: UsageRecord, customer_name: str | None, key_name: str | None, actor) -> dict:
    item = {
        "id": row.id,
        "customer_id": row.customer_id,
        "customer_name": customer_name,
        "model": row.model,
        "stream": row.stream,
        "started_at": dstr(row.started_at),
        "finished_at": dstr(row.finished_at),
        "outcome": row.outcome,
        "usage_source": row.usage_source,
        "needs_reconcile": row.needs_reconcile,
        "prompt_tokens": row.prompt_tokens,
        "cached_tokens": row.cached_tokens,
        "completion_tokens": row.completion_tokens,
        "reasoning_tokens": row.reasoning_tokens,
        "amount": money8(row.amount),
    }
    if can_see_request_ids(actor):
        item.update(
            request_id=row.request_id,
            upstream_request_id=row.upstream_request_id,
            upstream_model_reported=row.upstream_model_reported,
            sent_model=row.sent_model,
            channel_id=row.channel_id,
            config_revision=row.config_revision,
            cost_amount=money8(row.cost_amount),
            price_input=f"{row.price_input:.8f}",
            price_cached=f"{row.price_cached:.8f}",
            price_output=f"{row.price_output:.8f}",
            cost_input=f"{row.cost_input:.8f}",
            cost_cached=f"{row.cost_cached:.8f}",
            cost_output=f"{row.cost_output:.8f}",
        )
    if can_see_keys(actor):
        item.update(key_id=row.key_id, key_name=key_name)
    return item


async def list_usage(
    db: AsyncSession,
    actor,
    filters: Filters,
    *,
    page: int,
    page_size: int,
) -> dict:
    u, c, k = UsageRecord, Customer, ApiKey
    query = (
        select(u, c.name.label("customer_name"), k.name.label("key_name"))
        .select_from(u)
        .join(c, (c.id == u.customer_id) & c.tenant_id.in_(business_scope()))
        .outerjoin(k, (k.id == u.key_id) & (k.customer_id == c.id) & (k.tenant_id == c.tenant_id))
    )
    query = filters.apply(query)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (
        await db.execute(
            query.order_by(u.started_at.desc(), u.id.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    return {
        "page": page,
        "page_size": page_size,
        "total": total or 0,
        "financial": financial(actor),
        "items": [usage_item(row[0], row[1], row[2], actor) for row in rows],
    }


async def usage_detail(db: AsyncSession, actor, usage_id: UUID) -> dict | None:
    u, c, k = UsageRecord, Customer, ApiKey
    row = (
        await db.execute(
            select(u, c.name.label("customer_name"), k.name.label("key_name"))
            .select_from(u)
            .join(c, (c.id == u.customer_id) & c.tenant_id.in_(business_scope()))
            .outerjoin(
                k, (k.id == u.key_id) & (k.customer_id == c.id) & (k.tenant_id == c.tenant_id)
            )
            .where(u.id == usage_id)
        )
    ).first()
    return None if row is None else usage_item(row[0], row[1], row[2], actor)


@dataclass
class _Group:
    requests: int = 0
    completed: int = 0
    estimated: int = 0
    missing: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    usage_amount: Decimal = Decimal(0)
    known_cost: Decimal = Decimal(0)
    net_micro: int = 0

    def add(self, row: UsageRecord, missing: bool) -> None:
        self.requests += 1
        self.completed += row.outcome == "completed"
        self.estimated += row.usage_source == USAGE_ESTIMATED
        self.missing += missing
        self.prompt_tokens += row.prompt_tokens
        self.cached_tokens += row.cached_tokens
        self.completion_tokens += row.completion_tokens
        self.usage_amount += row.amount
        if not missing and row.cost_amount is not None:
            self.known_cost += row.cost_amount

    def out(self, *, financial_fields: bool) -> dict:
        result = {
            "requests": self.requests,
            "completed": self.completed,
            "estimated": self.estimated,
            "missing": self.missing,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "usage_amount": money8(self.usage_amount),
            "net_consumption": f"{Decimal(self.net_micro) / 1_000_000:.6f}",
        }
        if financial_fields:
            result["known_cost"] = money8(self.known_cost)
        return result


async def operations_report(
    db: AsyncSession,
    actor,
    range_: Range,
    *,
    customer_id: UUID | None,
    model: str | None,
    billing_effective_at: datetime | None,
) -> dict:
    report = await margin_report(
        db,
        range_.start,
        range_.end,
        customer=customer_id,
        model=model,
        billing_effective_at=billing_effective_at,
    )
    u = UsageRecord
    filters = Filters(range_=range_, customer_id=customer_id, model=model)
    daily: dict[str, _Group] = defaultdict(_Group)
    by_model: dict[str, _Group] = defaultdict(_Group)
    by_customer: dict[UUID, _Group] = defaultdict(_Group)
    usage_updated = None
    ledger_updated = None

    query = filters.apply(
        select(
            u.started_at,
            u.finished_at,
            u.outcome,
            u.usage_source,
            u.needs_reconcile,
            u.prompt_tokens,
            u.cached_tokens,
            u.completion_tokens,
            u.reasoning_tokens,
            u.amount,
            u.cost_amount,
            u.model,
            u.customer_id,
        )
    )
    async for row in await db.stream(query.execution_options(yield_per=1000)):
        missing = row.cost_amount is None or (
            row.usage_source == USAGE_NONE and row.needs_reconcile
        )
        day_key = utc(row.started_at).astimezone(BEIJING).date().isoformat()
        daily[day_key].add(row, missing)
        by_model[row.model].add(row, missing)
        by_customer[row.customer_id].add(row, missing)
        if usage_updated is None or utc(row.finished_at) > usage_updated:
            usage_updated = utc(row.finished_at)

    # Revenue net by ledger posting day; same join basis as margin_report.
    entry, original, usage = LedgerEntry, aliased(LedgerEntry), UsageRecord
    charge_query = (
        select(
            entry.entry_type,
            entry.amount_micro,
            entry.created_at,
            entry.customer_id,
            usage.model,
        )
        .outerjoin(
            original,
            and_(entry.reverses_entry_id == original.id, original.customer_id == entry.customer_id),
        )
        .outerjoin(
            usage,
            and_(
                usage.request_id == func.coalesce(original.request_id, entry.request_id),
                usage.customer_id == entry.customer_id,
            ),
        )
        .where(
            entry.customer_id.in_(legacy_enterprises()),
            entry.created_at >= range_.start,
            entry.created_at < range_.end,
            (entry.entry_type == LEDGER_CHARGE)
            | and_(entry.entry_type == LEDGER_REVERSAL, original.entry_type == LEDGER_CHARGE),
        )
    )
    if customer_id is not None:
        charge_query = charge_query.where(entry.customer_id == customer_id)
    if model is not None:
        charge_query = charge_query.where(usage.model == model)
    async for row in await db.stream(charge_query.execution_options(yield_per=1000)):
        net = -int(row.amount_micro)
        created = utc(row.created_at)
        if ledger_updated is None or created > ledger_updated:
            ledger_updated = created
        day_key = created.astimezone(BEIJING).date().isoformat()
        daily[day_key].net_micro += net
        by_model[row.model or "(unknown)"].net_micro += net
        by_customer[row.customer_id].net_micro += net

    updated = max(
        [value for value in (usage_updated, ledger_updated) if value is not None],
        default=None,
    )
    names = dict(
        (
            await db.execute(
                select(Customer.id, Customer.name).where(Customer.tenant_id.in_(business_scope()))
            )
        ).all()
    )
    fin = financial(actor)
    summary = {
        "requests": report.usage.requests,
        "completed": sum(g.completed for g in daily.values()),
        "estimated": report.usage.estimated,
        "missing": report.usage.missing_cost,
        "pending_review": report.usage.pending_review,
        "unsettled": report.usage.unsettled,
        "unverified": report.usage.unverified,
        "prompt_tokens": report.usage.prompt_tokens,
        "cached_tokens": report.usage.cached_tokens,
        "completion_tokens": report.usage.completion_tokens,
        "charged": f"{Decimal(report.charged_micro) / 1_000_000:.6f}",
        "reversed": f"{Decimal(report.reversed_micro) / 1_000_000:.6f}",
        "net_consumption": f"{report.net:.6f}",
        "cross_day_charges": report.cross_day_charges,
        "cross_day_reversals": report.cross_day_reversals,
        "unmatched_entries": report.unmatched_entries,
        "cost_coverage": (
            f"{report.usage.requests - report.usage.missing_cost}/{report.usage.requests}"
        ),
        "missing_cost": report.usage.missing_cost,
    }
    if fin:
        summary.update(
            known_cost=money8(report.usage.known_cost),
            estimated_profit=None if report.profit is None else f"{report.profit:.8f}",
            margin_rate=None if report.rate is None else f"{report.rate:.2f}",
        )
    return {
        "range": {
            "from": range_.start_date.isoformat(),
            "to": range_.end_date.isoformat(),
            "start": range_.start.isoformat(),
            "end": range_.end.isoformat(),
        },
        "generated_at": datetime.now(UTC).isoformat(),
        "data_updated_at": updated.isoformat() if updated else None,
        "financial": fin,
        "summary": summary,
        "daily": [{"date": day, **daily[day].out(financial_fields=fin)} for day in sorted(daily)],
        "by_model": [
            {"model": key, **by_model[key].out(financial_fields=fin)}
            for key in sorted(by_model, key=lambda x: (-by_model[x].requests, x))
        ],
        "by_customer": [
            {
                "customer_id": cid,
                "customer_name": names.get(cid),
                **by_customer[cid].out(financial_fields=fin),
            }
            for cid in sorted(by_customer, key=lambda x: (-by_customer[x].requests, str(x)))
        ],
    }


def audit_item(event: AuditEvent, actor) -> dict:
    details = event.details or {}
    source = details.get("source") if details.get("source") in ("web", "cli") else None
    return {
        "id": event.id,
        "created_at": dstr(event.created_at),
        "operator": event.operator,
        "action": event.action,
        "object_type": event.object_type,
        "object_id": event.object_id,
        "result": event.result,
        "source": source,
        "details": (
            {
                k: v
                for k, v in details.items()
                if k
                not in (
                    "key_id",
                    "keys",
                    "key_count",
                    "active_keys",
                    "explicit_keys",
                    "wildcard_keys",
                )
            }
            if actor.role == "finance" and actor.reports_open
            else details
        )
        if financial(actor)
        else {},
    }


def redact_run_summary(summary: dict) -> dict:
    return {k: v for k, v in summary.items() if k in RECONCILE_SUMMARY_KEYS}
