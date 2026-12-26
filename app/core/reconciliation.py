"""Read-only daily comparison. The caller validates export completeness and DB isolation."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metering, report_scope
from app.core.billing import to_micro
from app.db.models import (
    HOLD_HELD,
    LEDGER_CHARGE,
    USAGE_ESTIMATED,
    BalanceHold,
    LedgerEntry,
    ReconciliationFinding,
    UsageRecord,
)

if TYPE_CHECKING:
    from app.core.upstream_detail import UpstreamDetail

_TOKENS = ("prompt_tokens", "cached_tokens", "completion_tokens")
_NOT_SENT = {
    metering.ROUTE_CHANGED,
    metering.KEY_REVOKED,
    metering.QUEUE_TIMEOUT,
    metering.UPSTREAM_UNREACHABLE,
}
_FLASH = "deepseek-v4.1-flash"


def _utc(value: datetime) -> datetime:
    # SQLite returns naive timestamps even for timezone=True columns.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _forwarded(row: UsageRecord) -> bool:
    if row.upstream_request_id:
        return True
    return row.outcome not in _NOT_SENT and not (
        row.outcome in (metering.CLIENT_DISCONNECTED, metering.GATEWAY_ERROR)
        and not row.needs_reconcile
    )


def _tokens(row: UsageRecord | UpstreamDetail) -> dict[str, int]:
    return {field: getattr(row, field) for field in _TOKENS}


def _empty_group() -> dict:
    return {side: dict.fromkeys(("count", *_TOKENS), 0) for side in ("local", "upstream")}


def _add(group: dict, side: str, row: UsageRecord | UpstreamDetail) -> None:
    totals = group[side]
    totals["count"] += 1
    for field in _TOKENS:
        totals[field] += getattr(row, field)


def _finding(
    kind: str,
    severity: str,
    row: UsageRecord | None,
    detail: UpstreamDetail | None = None,
    **values,
) -> ReconciliationFinding:
    if row:
        values["local"] = dict(
            _tokens(row),
            reasoning_tokens=row.reasoning_tokens,
            outcome=row.outcome,
            model=row.model,
            sent_model=row.sent_model,
            reported_model=row.upstream_model_reported,
            started_at=_utc(row.started_at).isoformat(),
        )
        values["estimated"] = row.usage_source == USAGE_ESTIMATED
    if detail:
        values["upstream"] = dict(
            _tokens(detail),
            think_tokens=detail.think_tokens,
            status_code=detail.status_code,
            call_result=detail.call_result,
            model=detail.inference_name,
            started_at=detail.start_time.isoformat() if detail.start_time else None,
        )
    if row and detail:
        values["local_minus_upstream"] = {k: getattr(row, k) - getattr(detail, k) for k in _TOKENS}
    return ReconciliationFinding(
        finding_type=kind,
        severity=severity,
        request_id=row.request_id if row else None,
        upstream_request_id=row.upstream_request_id
        if row
        else detail.request_id
        if detail
        else None,
        customer_id=row.customer_id if row else None,
        key_id=row.key_id if row else None,
        model=row.model if row else detail.inference_name if detail else None,
        details=values,
    )


def _check_pair(row: UsageRecord, detail: UpstreamDetail) -> ReconciliationFinding | None:
    errors, review = [], []
    if row.usage_source == USAGE_ESTIMATED:
        review.append("estimated")
    elif row.needs_reconcile:
        review.append("incomplete_usage")
    if detail.think_tokens:
        review.append("ambiguous_completion_tokens")
    for field in _TOKENS:
        if getattr(row, field) != getattr(detail, field):
            uncertain = (
                row.needs_reconcile
                or row.usage_source == USAGE_ESTIMATED
                or (field == "completion_tokens" and detail.think_tokens)
            )
            (review if uncertain else errors).append(field)
    sent = row.sent_model or row.model
    if not detail.inference_name:
        review.append("missing_model")
    elif sent != detail.inference_name:
        errors.append("model")
    if row.upstream_model_reported not in (None, sent) and not (
        sent == _FLASH and row.upstream_model_reported == _FLASH + "-1017"
    ):
        review.append("unverified_model_alias")
    status = detail.status_code or ""
    if not (len(status) == 3 and status.isdecimal() and 200 <= int(status) < 600):
        review.append("unknown_status")
    elif row.outcome in (metering.COMPLETED, metering.UPSTREAM_ERROR) and (
        (row.outcome == metering.COMPLETED) != status.startswith("2")
    ):
        errors.append("status")
    if (
        detail.call_result is not None
        and (row.outcome in (metering.COMPLETED, metering.UPSTREAM_ERROR))
        and (detail.call_result != (row.outcome == metering.COMPLETED))
    ):
        errors.append("call_result")
    if errors or review:
        return _finding(
            "field_mismatch" if errors else "needs_review",
            "error" if errors else "review",
            row,
            detail,
            fields=errors,
            reasons=review,
        )
    return None


async def _check_charges(
    session: AsyncSession,
    start: datetime,
    end: datetime,
    effective: datetime | None,
    rows: list[UsageRecord],
) -> list[ReconciliationFinding]:
    # Use the usage day for linked charges, the posting day only for orphans. A late settlement
    # should neither mask yesterday's discrepancy nor become today's orphan.
    findings = []
    charges = defaultdict(list)
    linked = UsageRecord.started_at
    stmt = (
        select(LedgerEntry, linked)
        .outerjoin(UsageRecord, UsageRecord.request_id == LedgerEntry.request_id)
        .where(
            *report_scope.companies(LedgerEntry.customer_id),
            *report_scope.requests(LedgerEntry.request_id),
            LedgerEntry.entry_type == LEDGER_CHARGE,
            ((linked >= start) & (linked < end))
            | (
                linked.is_(None)
                & (LedgerEntry.created_at >= start)
                & (LedgerEntry.created_at < end)
            ),
        )
    )
    for entry, started in await session.execute(stmt):
        if started is None:
            findings.append(
                ReconciliationFinding(
                    finding_type="charge_without_usage",
                    severity="error",
                    request_id=entry.request_id,
                    customer_id=entry.customer_id,
                    details={"entry_id": str(entry.id), "amount_micro": entry.amount_micro},
                )
            )
        else:
            charges[entry.request_id].append(entry)

    pending = set()
    stmt = select(BalanceHold).where(
        *report_scope.companies(BalanceHold.customer_id),
        *report_scope.requests(BalanceHold.request_id),
        BalanceHold.status == HOLD_HELD,
        BalanceHold.created_at >= start,
        BalanceHold.created_at < end,
    )
    for hold in await session.scalars(stmt):
        pending.add(hold.request_id)
        findings.append(
            ReconciliationFinding(
                finding_type="pending_hold",
                severity="review",
                request_id=hold.request_id,
                customer_id=hold.customer_id,
                details={"reserved_micro": hold.amount_micro},
            )
        )
    for row in rows:
        entries = charges[row.request_id]
        expected = to_micro(row.amount)
        if not entries:
            if (
                expected
                and (
                    report_scope.operating_owner.get()
                    or (effective is not None and _utc(row.started_at) >= effective)
                )
                and row.request_id not in pending
            ):
                findings.append(_finding("missing_charge", "error", row, expected_micro=expected))
            continue
        errors = []
        if len(entries) > 1:
            errors.append("duplicate_charge")
        if any(e.customer_id != row.customer_id for e in entries):
            errors.append("customer_id")
        if not expected:
            errors.append("zero_amount_charge")
        elif any(e.amount_micro != -expected for e in entries):
            errors.append("amount_micro")
        if errors:
            findings.append(
                _finding(
                    "charge_mismatch",
                    "error",
                    row,
                    fields=errors,
                    expected_micro=expected,
                    charges=[
                        dict(
                            entry_id=str(e.id),
                            customer_id=str(e.customer_id),
                            amount_micro=e.amount_micro,
                        )
                        for e in entries
                    ],
                )
            )
    return findings


async def compare(
    session: AsyncSession,
    details: list[UpstreamDetail],
    start: datetime,
    end: datetime,
    billing_effective_at: datetime | None,
    environment: str,
) -> tuple[dict, list[ReconciliationFinding]]:
    """Count each side on its own start date. Neighbour rows are ID lookup only.

    matched_count counts clean pairs; paired_count also includes uniquely linked discrepancies.
    Estimated is an orthogonal flag, not an additional finding for the same comparison.
    """
    day = timedelta(days=1)
    stmt = (
        select(UsageRecord)
        .where(
            *report_scope.companies(UsageRecord.customer_id),
            *report_scope.requests(UsageRecord.request_id),
            UsageRecord.started_at >= start - day,
            UsageRecord.started_at < end + day,
        )
        .order_by(UsageRecord.request_id)
    )
    local = defaultdict(list)
    today = []
    for row in await session.scalars(stmt):
        if start <= _utc(row.started_at) < end:
            today.append(row)
        if row.upstream_request_id:
            local[row.upstream_request_id].append(row)
    upstream = defaultdict(list)
    for detail in details:
        upstream[detail.request_id].append(detail)

    findings = []
    models, customers, keys = (
        defaultdict(_empty_group),
        defaultdict(_empty_group),
        defaultdict(_empty_group),
    )
    totals, unattributed = _empty_group(), _empty_group()
    matched = paired = estimated = skipped = adjacent = 0

    def aggregate(side, model, item, owner):
        _add(totals, side, item)
        _add(models[model or "(unknown)"], side, item)
        if owner:
            _add(customers[str(owner.customer_id)], side, item)
            _add(keys[str(owner.key_id)], side, item)
        else:
            _add(unattributed, side, item)

    for row in today:
        if not _forwarded(row):
            skipped += 1
            continue
        estimated += row.usage_source == USAGE_ESTIMATED
        aggregate("local", row.sent_model or row.model, row, row)
        uid = row.upstream_request_id
        group = upstream.get(uid, [])
        if not uid:
            findings.append(_finding("missing_id", "review", row))
        elif len(local[uid]) > 1 or len(group) > 1:
            findings.append(
                _finding(
                    "duplicate_id",
                    "error",
                    row,
                    local_count=len(local[uid]),
                    upstream_count=len(group),
                )
            )
        elif not group:
            reasons = []
            if row.needs_reconcile or row.usage_source == USAGE_ESTIMATED:
                reasons.append("incomplete_usage")
            if _utc(row.finished_at) >= end:
                reasons.append("cross_midnight")
            if row.upstream_model_reported == _FLASH or not row.upstream_model_reported:
                reasons.append("unverified_id_mapping")
            findings.append(
                _finding("only_local", "review" if reasons else "error", row, reasons=reasons)
            )

    for uid, group in upstream.items():
        candidates = local[uid]
        duplicate = len(group) > 1 or len(candidates) > 1
        owner = candidates[0] if uid and candidates and not duplicate else None
        for detail in group:
            aggregate("upstream", detail.inference_name, detail, owner)
        detail = group[0]
        if duplicate:
            if not any(start <= _utc(r.started_at) < end for r in candidates):
                findings.append(
                    _finding(
                        "duplicate_id",
                        "error",
                        None,
                        detail,
                        local_count=len(candidates),
                        upstream_count=len(group),
                    )
                )
        elif not owner:
            findings.append(
                _finding(
                    "only_upstream" if uid else "missing_id",
                    "error" if uid else "review",
                    None,
                    detail,
                )
            )
        else:
            paired += 1
            adjacent += not start <= _utc(owner.started_at) < end
            issue = _check_pair(owner, detail)
            if (
                report_scope.operating_owner.get()
                and not issue
                and owner.upstream_model_reported == _FLASH
            ):
                issue = _finding(
                    "needs_review", "review", owner, detail, reasons=["unverified_id_mapping"]
                )
            if issue:
                findings.append(issue)
            else:
                matched += 1
    findings.extend(await _check_charges(session, start, end, billing_effective_at, today))
    return dict(
        environment=environment,
        matched_count=matched,
        paired_count=paired,
        adjacent_count=adjacent,
        estimated_count=estimated,
        not_forwarded_count=skipped,
        totals=totals,
        models=models,
        customers=customers,
        keys=keys,
        unattributed=unattributed,
        issues=dict(Counter(f.finding_type for f in findings)),
        billing_effective_at=billing_effective_at.isoformat() if billing_effective_at else None,
    ), findings
