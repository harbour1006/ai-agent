"""Stage 7 reports on a private SQLite database; no upstream or webhook calls."""

import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.config import DEFAULT_MODELS_FILE, OperationsSettings
from app.core import ops_alerts
from app.core.margin import margin_report
from app.db.models import AuditEvent, Base, LedgerEntry, UpstreamBalanceSnapshot, UsageRecord
from app.db.session import create_engine, create_session_factory
from scripts.reports import register_reports, run_report

DAY = datetime(2025, 1, 30, 16, tzinfo=UTC)
NEXT = DAY + timedelta(days=1)
CUSTOMER = uuid4()
ESTIMATE = "upstream estimate --account default"
SNAPSHOT = "upstream snapshot --account default --operator admin --amount"
MARGIN = "report margin --from 2025-01-31 --to 2025-01-31"


@pytest.fixture
async def sessions():
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def settings():
    return OperationsSettings(
        database_url="sqlite+aiosqlite:///gateway_test.sqlite3",
        models_file=DEFAULT_MODELS_FILE,
        billing_effective_at=DAY,
        upstream_low_balance_threshold=None,
        _env_file=None,
    )


@pytest.fixture
def cli(sessions, settings, capsys):
    parser = argparse.ArgumentParser()
    register_reports(parser.add_subparsers(dest="group", required=True))

    async def run(command):
        assert await run_report(parser.parse_args(command.split()), sessions, settings) == 0
        return capsys.readouterr().out

    return run


def usage(request, at=DAY, cost="0.00050001", **changes):
    fields = dict(
        request_id=request,
        customer_id=CUSTOMER,
        key_id=uuid4(),
        model="old",
        stream=True,
        started_at=at,
        finished_at=at,
        outcome="ok",
        prompt_tokens=1830,
        cached_tokens=1792,
        completion_tokens=30,
        reasoning_tokens=30,
        usage_source="upstream",
        price_input=1,
        price_cached=1,
        price_output=1,
        cost_input=2,
        cost_cached=1,
        cost_output=8,
        amount=Decimal("0.00038768"),
        cost_amount=Decimal(cost),
        needs_reconcile=False,
    )
    return UsageRecord(**(fields | changes))


def entry(kind, micro, request=None, at=DAY, original=None, customer=CUSTOMER):
    return LedgerEntry(
        id=uuid4(),
        entry_type=kind,
        amount_micro=micro,
        balance_after_micro=0,
        customer_id=customer,
        created_at=at,
        request_id=request,
        reverses_entry_id=original,
        topup_order_id=uuid4() if kind == "topup" else None,
    )


async def test_historical_cost_and_actual_revenue(sessions, cli):
    topup = entry("topup", 10_000_000)
    charge = entry("charge", -388, "a")
    async with sessions.begin() as s:
        s.add_all(
            [
                topup,
                charge,
                entry("reversal", -10_000_000, original=topup.id),
                entry("credit", 100),
                entry("debit", -20),
                usage("a"),
                usage("b", amount=Decimal("0.000134")),
                entry("charge", -134, "b"),
                entry("reversal", 388, at=NEXT, original=charge.id),
            ]
        )
    out = await cli(MARGIN)
    assert "environment=demo" in out
    assert "charged_micro=522 reversed_micro=0 net=0.000522" in out
    assert "known_cost=0.00100002" in out and "estimated_margin=-0.00047802" in out
    assert "margin_rate=-91.57%" in out and "tokens=3720" in out
    out = await cli("report margin --from 2025-02-01 --to 2025-02-01 --model old")
    assert "requests=0" in out and "net=-0.000388" in out
    assert "cross_day_reversals=1" in out and "margin_rate=不适用" in out


async def test_filters_and_late_charge(sessions, cli):
    other = uuid4()
    async with sessions.begin() as s:
        s.add_all(
            [
                usage("old", DAY - timedelta(seconds=1)),
                entry("charge", -388, "old"),
                usage("other", customer_id=other),
                entry("charge", -388, "other", customer=other),
                usage("new", model="new"),
                entry("charge", -388, "new"),
            ]
        )
    out = await cli(f"{MARGIN} --model old --customer {CUSTOMER}")
    assert "charged_micro=388" in out and "cross_day_charges=1" in out and "requests=0" in out


async def test_unknown_cost_unsettled_and_zero_revenue(sessions, cli):
    async with sessions.begin() as s:
        s.add_all(
            [
                usage("pending", usage_source="estimated", needs_reconcile=True),
                usage(
                    "lost",
                    cost="0",
                    usage_source="none",
                    amount=0,
                    needs_reconcile=True,
                    prompt_tokens=0,
                    cached_tokens=0,
                    completion_tokens=0,
                    reasoning_tokens=None,
                ),
            ]
        )
    out = await cli(MARGIN)
    assert "unsettled=1" in out and "estimated=1 pending_review=2" in out
    assert "cost_coverage=1/2" in out and "estimated_margin=不完整 margin_rate=不适用" in out
    async with sessions() as s:
        report = await margin_report(s, DAY, NEXT)
        assert report.usage.unverified == 1 and not report.usage.unsettled


async def test_observations_rebase_and_alert(sessions, settings, cli, monkeypatch):
    alert = AsyncMock()
    monkeypatch.setattr(ops_alerts, "send_alert", alert)
    async with sessions.begin() as s:
        s.add_all([usage("first", cost="1.00000001"), usage("second", NEXT, cost="2")])
    out = await cli(ESTIMATE)
    assert "known_cost=3.00000001" in out and "estimated_remaining" not in out
    await cli(f"{SNAPSHOT} 4 --at {DAY.isoformat()}")
    assert "estimated_remaining=0.99999999" in await cli(ESTIMATE)
    await cli(f"{SNAPSHOT} 5 --at 2025-02-01T00:00:00+08:00")
    assert "estimated_remaining=3.00000000" in await cli(ESTIMATE)
    alert.assert_not_awaited()
    settings.upstream_low_balance_threshold = Decimal("3.01")
    await cli(ESTIMATE)
    alert.assert_awaited_once_with(
        settings, "upstream_low_balance", {"environment": "demo", "missing_cost": 0}
    )
    async with sessions() as s:
        events = (await s.scalars(select(AuditEvent))).all()
        assert len(events) == 2 and all(e.operator == "admin" for e in events)
        assert {e.object_id for e in events} == {
            str(i) for i in await s.scalars(select(UpstreamBalanceSnapshot.id))
        }
        assert await s.scalar(select(func.count()).select_from(LedgerEntry)) == 0


async def test_snapshot_validation_and_atomicity(sessions, cli):
    with pytest.raises(ValueError, match="single matching"):
        await cli("upstream estimate --account unknown")
    with pytest.raises(ValueError, match="offset"):
        await cli(f"{SNAPSHOT} 0 --at 2025-01-01")
    with pytest.raises(SystemExit):
        await cli(f"{SNAPSHOT} 0.0000001")
    async with sessions.begin() as s:
        await s.execute(
            text(
                "CREATE TRIGGER reject BEFORE INSERT ON audit_events "
                "BEGIN SELECT RAISE(ABORT, 'reject'); END"
            )
        )
    with pytest.raises(IntegrityError):
        await cli(f"{SNAPSHOT} 0")
    async with sessions() as s:
        assert await s.scalar(select(UpstreamBalanceSnapshot)) is None
