import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.reconciliation import compare
from app.core.upstream_detail import load_details
from app.db.models import BalanceHold, LedgerEntry, UsageRecord
from app.db.session import create_engine, create_session_factory

START = datetime(2026, 12, 16, 16, tzinfo=UTC)
END = START + timedelta(days=1)
FIXTURE = Path(__file__).parent / "fixtures/upstream_detail/detail_2026-12-17.json"
DETAILS = load_details(json.loads(FIXTURE.read_text()))


@pytest.fixture
async def session(db):
    engine = create_engine(db.url)
    try:
        async with create_session_factory(engine)() as session:
            yield session
    finally:
        await engine.dispose()


def usage(key, rid, detail=DETAILS[0], **changes):
    values = dict(
        request_id=rid,
        upstream_request_id=detail.request_id,
        customer_id=key.customer_id,
        key_id=key.key_id,
        model=detail.inference_name,
        upstream_model_reported=detail.inference_name + "-1017",
        stream=False,
        started_at=detail.start_time,
        finished_at=detail.start_time,
        outcome="completed",
        prompt_tokens=detail.prompt_tokens,
        cached_tokens=detail.cached_tokens,
        completion_tokens=detail.completion_tokens,
        usage_source="upstream",
        price_input=1,
        price_cached=1,
        price_output=1,
        amount=Decimal("0.00038768"),
        cost_input=1,
        cost_cached=1,
        cost_output=1,
        cost_amount=0,
        needs_reconcile=False,
    )
    return UsageRecord(**(values | changes))


async def test_real_export_and_offsetting_mismatches(session, db):
    first, second = db.issue_key(), db.issue_key()
    a, b = usage(first, "a"), usage(second, "b", DETAILS[1])
    session.add_all([a, b])
    summary, findings = await compare(session, DETAILS, START, END, None, "business")
    assert summary["matched_count"] == 2 and not findings
    a.prompt_tokens += 1
    b.prompt_tokens -= 1
    summary, findings = await compare(session, DETAILS, START, END, None, "business")
    model = summary["models"][a.model]
    assert model["local"] == model["upstream"]
    assert summary["issues"] == {"field_mismatch": 2}
    assert {f.details["local_minus_upstream"]["prompt_tokens"] for f in findings} == {-1, 1}
    assert summary["customers"][str(first.customer_id)]["local"]["prompt_tokens"] == a.prompt_tokens
    assert summary["keys"][str(second.key_id)]["upstream"]["prompt_tokens"] == b.prompt_tokens + 1
    json.dumps([summary, [f.details for f in findings]])


async def test_duplicates_unattributed_missing_and_not_sent(session, db):
    key = db.issue_key()
    session.add_all(
        [
            usage(key, "a"),
            usage(key, "b"),
            usage(key, "missing", upstream_request_id=None),
            usage(key, "queue", upstream_request_id=None, outcome="queue_timeout", amount=0),
            usage(key, "absent", upstream_request_id="absent"),
        ]
    )
    summary, findings = await compare(session, DETAILS, START, END, None, "demo")
    assert summary["issues"] == dict(duplicate_id=2, missing_id=1, only_upstream=1, only_local=1)
    assert summary["unattributed"]["upstream"]["count"] == 2
    assert summary["not_forwarded_count"] == 1
    assert {f.request_id for f in findings if f.severity == "review"} == {"missing"}
    assert next(f for f in findings if f.finding_type == "only_upstream").customer_id is None


async def test_estimated_and_uncertain(session, db):
    key = db.issue_key()
    session.add_all(
        [
            usage(
                key,
                "a",
                outcome="client_disconnected",
                usage_source="estimated",
                needs_reconcile=True,
                prompt_tokens=0,
            ),
            usage(key, "b", DETAILS[1], completion_tokens=35),
        ]
    )
    details = [DETAILS[0], replace(DETAILS[1], think_tokens=5)]
    summary, findings = await compare(session, details, START, END, None, "demo")
    assert summary["estimated_count"] == 1
    assert summary["issues"] == {"needs_review": 2}
    assert all(f.severity == "review" for f in findings)
    b = next(f for f in findings if f.request_id == "b")
    assert b.details["upstream"]["think_tokens"] == 5
    assert b.details["upstream"]["completion_tokens"] == 30
    assert b.details["local"]["completion_tokens"] == 35


async def test_midnight_and_late_charge(session, db):
    key = db.issue_key()
    before = START - timedelta(seconds=1)
    session.add_all(
        [
            usage(key, "a", started_at=before, finished_at=START),
            usage(key, "b", DETAILS[1], started_at=START),
            charge(key, "a", -388, START),
        ]
    )
    summary, findings = await compare(session, [], START - timedelta(days=1), START, before, "demo")
    assert summary["totals"]["local"]["count"] == 1
    assert [f.severity for f in findings] == ["review"]
    summary, findings = await compare(session, DETAILS, START, END, None, "demo")
    assert summary["totals"]["local"]["count"] == 1
    assert summary["adjacent_count"] == 1 and summary["matched_count"] == 2 and not findings


def charge(key, rid, micro, when=START):
    return LedgerEntry(
        customer_id=key.customer_id,
        entry_type="charge",
        amount_micro=micro,
        request_id=rid,
        balance_after_micro=0,
        created_at=when,
    )


async def test_charge_rounding_missing_zero_customer_orphan_and_hold(session, db):
    a, b = db.issue_key(), db.issue_key()
    details = [replace(DETAILS[0], request_id=str(i)) for i in range(5)]
    session.add_all(
        [
            usage(a, d.request_id, d, amount=0 if i == 2 else Decimal("0.00038768"))
            for i, d in enumerate(details)
        ]
    )
    hold = BalanceHold(
        customer_id=a.customer_id, request_id="4", amount_micro=500, status="held", created_at=START
    )
    session.add_all(
        [
            charge(a, "0", -388),
            charge(b, "1", -387),
            charge(a, "2", -1),
            charge(b, "orphan", -1),
            hold,
        ]
    )
    summary, findings = await compare(session, details, START, END, START, "demo")
    assert summary["issues"] == dict(
        charge_mismatch=2, missing_charge=1, charge_without_usage=1, pending_hold=1
    )
    issues = {f.request_id: f for f in findings}
    assert issues["1"].details["fields"] == ["customer_id", "amount_micro"]
    assert issues["2"].details["fields"] == ["zero_amount_charge"]
    assert issues["3"].details["expected_micro"] == 388
    assert issues["4"].severity == "review" and hold.status == "held"
    assert not session.new and not session.dirty


async def test_status_cache_and_model(session, db):
    session.add(usage(db.issue_key(), "a"))
    detail = replace(
        DETAILS[0],
        status_code="500",
        cached_tokens=DETAILS[0].cached_tokens + 1,
        inference_name="another-model",
    )
    _, findings = await compare(session, [detail], START, END, None, "business")
    assert findings[0].details["fields"] == ["cached_tokens", "model", "status"]
