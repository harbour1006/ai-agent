"""Stage 7 invariants on the Alembic-created schema."""

from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import (
    AuditEvent,
    ReconciliationFinding,
    ReconciliationRun,
    UpstreamBalanceSnapshot,
    utcnow,
)
from tests.conftest import Db, Repository


def _run(fingerprint: str) -> ReconciliationRun:
    now = utcnow()
    return ReconciliationRun(
        environment="test",
        source_scope="daily",
        period_start=now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1),
        period_end=now.replace(hour=0, minute=0, second=0, microsecond=0),
        source_digest=fingerprint,
        rules_version="1",
        fingerprint=fingerprint,
        status="complete",
        summary={"review": 1},
        started_at=now,
        finished_at=now,
    )


def test_run_history_and_constraints(db: Db) -> None:
    async def check(repo: Repository) -> None:
        async with repo._sessions.begin() as session:
            first = _run("first")
            session.add(first)
            await session.flush()
            finding = ReconciliationFinding(
                run_id=first.id,
                finding_type="missing_id",
                severity="review",
                details={"estimated": True},
            )
            second = _run("second")
            second.previous_run_id = first.id
            second.summary = {"review": 0}
            session.add_all([finding, second])
        async with repo._sessions() as session:
            assert (await session.get(ReconciliationRun, second.id)).previous_run_id == first.id
            assert (await session.get(ReconciliationRun, first.id)).summary == {"review": 1}
            assert (await session.get(ReconciliationFinding, finding.id)).details == {
                "estimated": True
            }
        invalid = _run("empty-period")
        invalid.period_start = invalid.period_end
        bad_severity = ReconciliationFinding(
            run_id=first.id, finding_type="missing_id", severity="info", details={}
        )
        for row in (_run("first"), invalid, bad_severity):
            with pytest.raises(IntegrityError):
                async with repo._sessions.begin() as session:
                    session.add(row)

    db.run(check)


def test_snapshot_and_audit_defaults(db: Db) -> None:
    async def check(repo: Repository) -> None:
        async with repo._sessions.begin() as session:
            snapshot = UpstreamBalanceSnapshot(
                account="primary", balance_micro=9_000_000_001, observed_at=utcnow(), operator="ops"
            )
            session.add(snapshot)
            await session.flush()
            session.add(
                AuditEvent(
                    operator="ops",
                    action="snapshot",
                    object_type="snapshot",
                    object_id=str(snapshot.id),
                )
            )
        async with repo._sessions() as session:
            event = (await session.scalars(select(AuditEvent))).one()
            assert event.result == "success" and event.details == {}
            assert event.created_at and event.object_id == str(snapshot.id)
            assert (
                await session.get(UpstreamBalanceSnapshot, snapshot.id)
            ).balance_micro == 9_000_000_001

    db.run(check)


def test_postgres_audit_append_only(db: Db) -> None:
    if not db.url.startswith("postgresql"):
        pytest.skip("PostgreSQL trigger")

    async def check(repo: Repository) -> None:
        async with repo._sessions.begin() as session:
            session.add(
                AuditEvent(operator="ops", action="review", object_type="finding", object_id="1")
            )
        for statement in (update(AuditEvent).values(operator="other"), delete(AuditEvent)):
            with pytest.raises(DBAPIError, match="audit_events is append-only"):
                async with repo._sessions.begin() as session:
                    await session.execute(statement)
        async with repo._sessions() as session:
            assert (await session.scalars(select(AuditEvent.operator))).one() == "ops"

    db.run(check)
