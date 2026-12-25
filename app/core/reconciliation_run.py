"""Serialize daily snapshots; financial tables are only read, never repaired."""

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.audit import record_audit
from app.core.ops_alerts import send_alert
from app.core.payment_report import reconcile_payments
from app.core.reconciliation import compare
from app.core.tenancy import business_audit_scope
from app.core.upstream_detail import BEIJING, InputError, load_day
from app.db.models import (
    AuditEvent,
    utcnow,
)
from app.db.models import (
    ReconciliationFinding as Finding,
)
from app.db.models import (
    ReconciliationRun as Run,
)
from app.db.repo import BalanceRepository

RULES = "daily-v2-sent-model"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def report(run):
    return dict(
        run_id=str(run.id),
        previous_run_id=run.previous_run_id,
        status=run.status,
        summary=run.summary,
        exit_code=2 if run.status != "completed" else int(bool(run.summary["issues"])),
    )


async def execute(sessions, settings, day, operator, single=None):
    start = datetime.combine(day, time.min, BEIJING).astimezone(UTC)
    env = settings.environment
    folder = settings.reconciliation_inbox / day.isoformat()
    try:
        rows, source = load_day(day, folder, single)
        failure = None
    except InputError as exc:
        rows, source = [], ""
        failure = str(exc)
    try:
        result, notice = await _save(sessions, settings, start, operator, rows, source, failure)
    except (OSError, SQLAlchemyError, TimeoutError):
        await send_alert(
            settings, "reconciliation_unavailable", dict(environment=env, date=str(day))
        )
        raise
    if notice:
        await send_alert(
            settings,
            "reconciliation_" + result["status"],
            dict(
                environment=env,
                date=str(day),
                run_id=result["run_id"],
                count=sum(notice.values()),
                types=notice,
            ),
        )
    return result


async def execute_upload(
    sessions,
    settings,
    day,
    operator,
    rows,
    source,
):
    """Web path: rows are already fully validated; no filesystem paths are accepted."""
    start = datetime.combine(day, time.min, BEIJING).astimezone(UTC)
    try:
        result, notice = await _save(
            sessions, settings, start, operator, rows, source, None, audit_source="web"
        )
    except (OSError, SQLAlchemyError, TimeoutError):
        await send_alert(
            settings,
            "reconciliation_unavailable",
            dict(environment=settings.environment, date=str(day)),
        )
        raise
    if notice:
        await send_alert(
            settings,
            "reconciliation_" + result["status"],
            dict(
                environment=settings.environment,
                date=str(day),
                run_id=result["run_id"],
                count=sum(notice.values()),
                types=notice,
            ),
        )
    return result


async def _save(sessions, settings, start, operator, rows, source, failure, audit_source="cli"):
    env = settings.environment
    end = start + timedelta(days=1)
    async with sessions.begin() as session:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": start.toordinal()}
            )
        else:
            await session.execute(text("BEGIN IMMEDIATE"))
        began = utcnow()
        scope = select(Run).where(Run.environment == env, Run.period_start == start)
        previous = await session.scalar(scope.order_by(Run.started_at.desc()).limit(1))
        findings = []
        status = "completed"
        if failure:
            status = "incomplete"
            summary = {"environment": env, "reason": failure}
            kind = "missing_file" if "missing" in failure else "invalid_export"
            findings.append(
                Finding(finding_type=kind, severity="error", details={"reason": failure})
            )
        else:
            summary, findings = await compare(
                session, rows, start, end, settings.billing_effective_at, env
            )
            summary["charge_coverage"] = (
                "configured" if settings.billing_effective_at else "start_unknown"
            )
            if env == "demo" and settings.mock_payment_enabled:
                payments = await reconcile_payments(session, start, end)
                summary["payment_differences"] = len(payments.differences)
                for reason in payments.differences:
                    findings.append(
                        Finding(
                            finding_type="payment_mismatch",
                            severity="error",
                            details={"reason": reason},
                        )
                    )
            for mismatch in await BalanceRepository(sessions).verify():
                findings.append(
                    Finding(
                        finding_type="balance_mismatch",
                        severity="error",
                        customer_id=mismatch.customer_id,
                        details={k: v for k, v in vars(mismatch).items() if k != "customer_id"},
                    )
                )
        issues = Counter(f.finding_type for f in findings)
        signature = digest(
            sorted(
                digest(
                    [
                        f.finding_type,
                        f.severity,
                        f.customer_id,
                        f.request_id,
                        f.upstream_request_id,
                        f.details,
                    ]
                )
                for f in findings
            )
        )
        summary.update(
            issues=dict(issues),
            review_count=sum(f.severity == "review" for f in findings),
            error_count=sum(f.severity == "error" for f in findings),
            issue_digest=signature,
        )
        # Chain revisions so a correction reverting to a previous state becomes current again.
        state = digest([env, start, source, RULES, summary])
        if previous and previous.summary.get("state_digest") == state:
            record_audit(
                session,
                operator,
                "reconcile.reuse",
                "run",
                previous.id,
                {"source": audit_source, "date": start.date().isoformat()},
            )
            return report(previous), None
        summary["state_digest"] = state
        parent = previous.id if previous else None
        run = Run(
            id=uuid4(),
            environment=env,
            source_scope="all",
            period_start=start,
            period_end=end,
            source_digest=source,
            rules_version=RULES,
            fingerprint=digest([state, parent]),
            status=status,
            summary=summary,
            previous_run_id=parent,
            started_at=began,
            finished_at=utcnow(),
        )
        session.add(run)
        await session.flush()
        for finding in findings:
            finding.run_id = run.id
        session.add_all(findings)
        record_audit(
            session,
            operator,
            "reconcile.run",
            "run",
            run.id,
            {"status": status, "count": len(findings), "source": audit_source},
            result=status,
        )
        unchanged = previous and previous.summary.get("issue_digest") == signature
        return report(run), None if unchanged else dict(issues)


async def show(sessions, run_id, env):
    async with sessions() as session:
        run = await session.get(Run, run_id)
        if not run or run.environment != env:
            raise ValueError("unknown batch")
        stmt = (
            select(Finding).where(Finding.run_id == run.id).order_by(Finding.created_at, Finding.id)
        )
        reviews = await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.identity_scope == str(business_audit_scope(session)),
                AuditEvent.action == "reconcile.review",
                AuditEvent.details["run_id"].as_string() == str(run_id),
            )
            .order_by(AuditEvent.created_at)
        )
        latest = {
            r.object_id: dict(operator=r.operator, reason=r.details["reason"], at=r.created_at)
            for r in reviews
        }
        return dict(
            run_id=run.id,
            status=run.status,
            previous_run_id=run.previous_run_id,
            period_start=run.period_start,
            period_end=run.period_end,
            summary=run.summary,
            findings=[
                dict(
                    id=f.id,
                    type=f.finding_type,
                    severity=f.severity,
                    customer_id=f.customer_id,
                    key_id=f.key_id,
                    model=f.model,
                    request_id=f.request_id,
                    upstream_request_id=f.upstream_request_id,
                    details=f.details,
                    review=latest.get(str(f.id)),
                )
                for f in await session.scalars(stmt)
            ],
        )


async def review(sessions, finding_id, env, operator, reason, conclusion="follow_up", source="cli"):
    reason = reason.strip()
    if conclusion not in ("follow_up", "no_adjustment"):
        raise ValueError("invalid review conclusion")
    if not re.fullmatch(r"[\w .，。-]{1,160}", reason) or re.search(
        r"(?i)gw-|sk-|bearer|authorization", reason
    ):
        raise ValueError("use a short non-sensitive reason")
    async with sessions.begin() as session:
        run_id = await session.scalar(
            select(Run.id).join(Finding).where(Finding.id == finding_id, Run.environment == env)
        )
        if not run_id:
            raise ValueError("unknown finding")
        record_audit(
            session,
            operator,
            "reconcile.review",
            "finding",
            finding_id,
            {"reason": reason, "run_id": str(run_id), "conclusion": conclusion, "source": source},
        )
        return {"reviewed": str(finding_id), "run_id": str(run_id), "conclusion": conclusion}
