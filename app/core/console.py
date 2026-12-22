"""Customer-only read models. Scope all lookups and both sides of every join."""

from datetime import datetime

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import aliased

from app.core.billing import to_micro
from app.core.catalog import config_prices, display
from app.core.margin import utc
from app.core.overview import yuan
from app.db.models import ApiKey, BalanceHold, LedgerEntry, TopupOrder, UsageRecord


def key_view(key):
    return dict(
        id=key.id,
        name=key.name,
        masked_key=f"{key.key_prefix}…{key.key_last4}",
        status=key.status,
        allowed_models=key.allowed_models,
        rpm_limit=key.rpm_limit,
        concurrency_limit=key.concurrency_limit,
        created_at=utc(key.created_at),
        last_used_at=utc(key.last_used_at) if key.last_used_at else None,
        revoked_at=utc(key.revoked_at) if key.revoked_at else None,
    )


def model_views(routes, policy, keys, selected=False):
    allowed = {m.lower() for m in policy.allowed_models} if policy else None
    grants = {m.lower() for key in keys if key.status == "active" for m in key.allowed_models}
    result = []
    for route in routes:
        name = route.id.lower()
        if allowed is not None and name not in allowed:
            continue
        callable_ = "*" in grants or name in grants
        if not callable_ and (selected or allowed is None):
            continue
        result.append(
            dict(
                id=route.id,
                default_max_tokens=route.default_max_tokens,
                sale=display(config_prices(route, "price")),
                callable=callable_,
                grantable=bool(policy and policy.self_service),
            )
        )
    return result


def outcome():
    code = UsageRecord.outcome
    return case(
        (
            code.in_(
                [
                    "completed",
                    "client_disconnected",
                    "queue_timeout",
                    "route_changed",
                    "key_revoked",
                ]
            ),
            code,
        ),
        (code == "upstream_timeout", "timeout"),
        else_="failed",
    )


def usage_query(cid):
    u, k, e, h = UsageRecord, ApiKey, LedgerEntry, BalanceHold
    rev = aliased(e)
    return (
        select(u, k.name, e.amount_micro, rev.amount_micro, h.status, outcome())
        .select_from(u)
        .outerjoin(k, and_(k.id == u.key_id, k.customer_id == cid))
        .outerjoin(
            e, and_(e.customer_id == cid, e.request_id == u.request_id, e.entry_type == "charge")
        )
        .outerjoin(
            rev,
            and_(
                rev.customer_id == cid, rev.reverses_entry_id == e.id, rev.entry_type == "reversal"
            ),
        )
        .outerjoin(h, and_(h.customer_id == cid, h.request_id == u.request_id))
        .where(u.customer_id == cid)
        .order_by(u.started_at.desc(), u.id.desc())
    )


def usage_view(row, cutoff: datetime | None):
    u, name, charge, reversal, hold, result = row
    actual = None
    if charge is not None:
        status = "reversed" if reversal is not None else "charged"
        actual = yuan(-charge)
    elif hold == "held":
        status = "pending"
    elif to_micro(u.amount) == 0:
        status = "free"
        actual = yuan(0)
    elif cutoff and utc(u.started_at) >= cutoff:
        status = "pending"
    else:
        status = "unknown"
    return dict(
        id=u.id,
        key_id=u.key_id if name is not None else None,
        key_name=name,
        request_id=u.request_id,
        model=u.model,
        stream=u.stream,
        started_at=utc(u.started_at),
        finished_at=utc(u.finished_at),
        outcome=result,
        usage_source=u.usage_source,
        needs_reconcile=u.needs_reconcile,
        prompt_tokens=u.prompt_tokens,
        cached_tokens=u.cached_tokens,
        completion_tokens=u.completion_tokens,
        reasoning_tokens=u.reasoning_tokens,
        amount=f"{u.amount:.8f}",
        charged=actual,
        reversed=yuan(reversal or 0),
        settlement=status,
    )


def ledger_query(cid):
    e = LedgerEntry
    original, rev = aliased(e), aliased(e)
    return (
        select(e, original.id, rev.id, UsageRecord.request_id, TopupOrder.id)
        .select_from(e)
        .outerjoin(original, and_(original.customer_id == cid, original.id == e.reverses_entry_id))
        .outerjoin(rev, and_(rev.customer_id == cid, rev.reverses_entry_id == e.id))
        .outerjoin(
            UsageRecord,
            and_(
                UsageRecord.customer_id == cid,
                UsageRecord.request_id == func.coalesce(e.request_id, original.request_id),
            ),
        )
        .outerjoin(
            TopupOrder,
            and_(
                TopupOrder.customer_id == cid,
                TopupOrder.id == func.coalesce(e.topup_order_id, original.topup_order_id),
            ),
        )
        .where(e.customer_id == cid)
        .order_by(e.created_at.desc(), e.id.desc())
    )


def ledger_view(row):
    e, original, rev, rid, order = row
    return dict(
        id=e.id,
        entry_type=e.entry_type,
        amount=yuan(e.amount_micro),
        balance_after=yuan(e.balance_after_micro),
        created_at=utc(e.created_at),
        request_id=rid,
        order_id=order,
        reverses_entry_id=original,
        reversed_by=rev,
    )


def order_query(cid):
    o, e = TopupOrder, LedgerEntry
    rev = aliased(e)
    return (
        select(o, e.id, rev.id)
        .select_from(o)
        .outerjoin(
            e,
            and_(
                e.customer_id == cid,
                e.topup_order_id == o.id,
                e.entry_type == "topup",
                e.amount_micro == o.amount_micro,
            ),
        )
        .outerjoin(rev, and_(rev.customer_id == cid, rev.reverses_entry_id == e.id))
        .where(o.customer_id == cid, o.channel == "mock")
        .order_by(o.created_at.desc(), o.id.desc())
    )


def order_view(row):
    o, entry, rev = row
    paid = o.status == "paid"
    return dict(
        id=o.id,
        amount=yuan(o.amount_micro),
        currency=o.currency,
        status=o.status,
        created_at=utc(o.created_at),
        expires_at=utc(o.expires_at),
        paid_at=utc(o.paid_at) if o.paid_at else None,
        credited_at=utc(o.credited_at) if o.credited_at else None,
        closed_at=utc(o.closed_at) if o.closed_at else None,
        entry_id=entry,
        reversed_by=rev,
        consistent=bool(entry and o.credited_at and o.paid_at)
        if paid
        else not (entry or o.credited_at or o.paid_at),
    )
