"""gwctl usage summary (T3.6) and scripts/reconcile.py (T3.7)."""

import asyncio
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.db.models import UsageRecord
from scripts import reconcile as rc
from scripts.gwctl import beijing_day_range
from scripts.gwctl import main_async as gwctl
from tests.conftest import Db, IssuedKey


def _record(key: IssuedKey, started_at: datetime, **overrides: object) -> dict:
    values = {
        "request_id": f"req_{uuid.uuid4().hex}",
        "upstream_request_id": str(uuid.uuid4()),
        "customer_id": key.customer_id,
        "key_id": key.key_id,
        "model": "deepseek-v4.1-flash",
        "upstream_model_reported": "deepseek-v4.1-flash-1017",
        "stream": False,
        "started_at": started_at,
        "finished_at": started_at,
        "outcome": "completed",
        "prompt_tokens": 1830,
        "cached_tokens": 1792,
        "completion_tokens": 30,
        "reasoning_tokens": 0,
        "usage_source": "upstream",
        "price_input": Decimal("2"),
        "price_cached": Decimal("0.04"),
        "price_output": Decimal("8"),
        "amount": Decimal("0.00038768"),
        "cost_input": Decimal("2"),
        "cost_cached": Decimal("0.04"),
        "cost_output": Decimal("8"),
        "cost_amount": Decimal("0.00038768"),
        "needs_reconcile": False,
    }
    values.update(overrides)
    return values


def _insert(db: Db, *rows: dict) -> None:
    async def insert(repo) -> None:  # noqa: ANN001
        for row in rows:
            await repo.insert_usage_record(row)

    db.run(insert)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_beijing_day_range() -> None:
    start, end = beijing_day_range(date(2026, 12, 17), date(2026, 12, 17))
    assert (start, end) == (utc(2026, 12, 16, 16), utc(2026, 12, 17, 16))
    with pytest.raises(ValueError):
        beijing_day_range(date(2026, 12, 2), date(2026, 12, 1))


def test_usage_summary(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    key = db.issue_key()
    other = db.issue_key()
    _insert(
        db,
        # 2026-12-17 00:00 Beijing == 2026-12-16 16:00 UTC: inside
        _record(key, utc(2026, 12, 16, 16, 0, 0)),
        _record(key, utc(2026, 12, 17, 15, 59, 59)),  # 23:59:59 Beijing: inside
        _record(
            key,
            utc(2026, 12, 17, 10),
            usage_source="estimated",
            needs_reconcile=True,
            prompt_tokens=7,
            cached_tokens=0,
            completion_tokens=10,
            reasoning_tokens=None,
            amount=Decimal("0.000094"),
            cost_amount=Decimal("0.000094"),
        ),
        _record(key, utc(2026, 12, 16, 15, 59, 59)),  # 23:59:59 the day before: outside
        _record(key, utc(2026, 12, 17, 16)),  # next day 00:00 Beijing: outside
        _record(other, utc(2026, 12, 17, 10)),  # another customer
    )
    argv = ["usage", "summary", "--customer", str(key.customer_id)]
    argv += ["--from", "2026-12-17", "--to", "2026-12-17"]
    assert asyncio.run(gwctl(argv, database_url=db.url)) == 0
    out = capsys.readouterr().out
    lines = dict(line.split(None, 1) for line in out.splitlines()[1:])
    assert lines["requests"] == "3"
    assert lines["prompt_tokens"] == str(1830 * 2 + 7)
    assert lines["cached_tokens"] == str(1792 * 2)
    assert lines["completion_tokens"].startswith(str(30 * 2 + 10))
    assert lines["amount"] == "0.00086936 yuan"  # 2 x 0.00038768 + 0.000094
    assert lines["estimated"] == "1"
    assert lines["needs_reconcile"] == "1"


def test_usage_summary_empty_and_bad_dates(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    key = db.issue_key()
    argv = ["usage", "summary", "--customer", str(key.customer_id), "--from", "2026-12-17"]
    assert asyncio.run(gwctl([*argv, "--to", "2026-12-17"], database_url=db.url)) == 0
    assert "amount             0" in capsys.readouterr().out
    assert asyncio.run(gwctl([*argv, "--to", "2026-12-01"], database_url=db.url)) == 1


# --- reconcile -------------------------------------------------------------------------------


def _detail(request_id: str, **overrides: object) -> dict:
    detail = {
        "requestId": request_id,
        "inferenceName": "deepseek-v4.1-flash",
        "apiKeyName": "<API_KEY_NAME>",
        "startTime": "2026-12-17 18:00:00",
        "totalTokens": 1860,
        "promptTokens": 1830,
        "completionTokens": 30,
        "thinkTokens": 0,
        "implicitlyCacheTokens": 1792,
        "explicitCacheTokens": 0,
        "statusCode": 200,
    }
    detail.update(overrides)
    return detail


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-17 18:00:00", utc(2026, 12, 17, 10)),  # Beijing wall clock
        ("2026-12-17T10:00:00Z", utc(2026, 12, 17, 10)),
        ("2026-12-17T18:00:00+08:00", utc(2026, 12, 17, 10)),
        (1797501600000, utc(2026, 12, 17, 10)),  # epoch ms
        (1797501600, utc(2026, 12, 17, 10)),  # epoch s
        ("1797501600000", utc(2026, 12, 17, 10)),
        (None, None),
    ],
)
def test_parse_time(value: object, expected: datetime | None) -> None:
    assert rc.parse_time(value) == expected


REAL_EXPORT = Path(__file__).parent / "fixtures" / "upstream_detail" / "detail_2026-12-17.json"


def real_export() -> dict:
    """The owner's real API Explorer export (2026-12-17), apiKeyName removed."""
    return json.loads(REAL_EXPORT.read_text(encoding="utf-8"))


def export_of(*details: dict) -> dict:
    """An export with the real envelope around the given records."""
    data = real_export()
    data["body"] = {"data": list(details), "total": len(details)}
    return data


def test_real_export_parses() -> None:
    data = real_export()
    # Regression: the envelope carries its own requestId; it is not a record.
    assert data["requestId"].startswith("reqId-")
    details = rc.load_details(data)
    assert [d.request_id for d in details] == [
        "4a7b31ee-c4d8-9b00-bc59-2405ad019c33",
        "d007529e-4790-9017-9b04-7766d607a732",
    ]
    first = details[0]
    assert (first.prompt_tokens, first.completion_tokens, first.think_tokens) == (31, 30, 0)
    assert first.cached_tokens == 0 and first.status_code == "200"
    assert first.inference_name == "deepseek-v4.1-flash"
    # "2026-12-17 14:18:26" is Beijing time.
    assert first.start_time == utc(2026, 12, 17, 6, 18, 26)
    start, end = rc.detail_window(details)
    assert (start, end) == (utc(2026, 12, 17, 6, 8, 26), utc(2026, 12, 17, 6, 28, 26))


def test_export_errors() -> None:
    data = real_export()
    with pytest.raises(rc.InputError, match="state"):
        rc.load_details({**data, "state": "ERROR", "errorCode": "X"})
    with pytest.raises(rc.InputError, match="one page"):
        rc.load_details({**data, "body": {**data["body"], "total": 50}})
    with pytest.raises(rc.InputError, match="empty"):
        rc.load_details(export_of())
    with pytest.raises(rc.InputError, match="duplicate"):
        rc.load_details(export_of(_detail("a"), _detail("a")))
    with pytest.raises(rc.InputError, match="not a number"):
        rc.load_details(export_of(_detail("a", promptTokens="many")))
    for bad in ({}, [], {"state": "OK", "body": []}, {"state": "OK", "body": {"data": [1]}}):
        with pytest.raises(rc.InputError):
            rc.load_details(bad)
    assert rc.load_details(export_of(_detail("a", promptTokens="10")))[0].prompt_tokens == 10


def _views(key: IssuedKey, *rows: dict) -> list[UsageRecord]:
    return [UsageRecord(**row) for row in rows]


def test_reconcile_classifies(db: Db) -> None:
    key = db.issue_key()
    at = utc(2026, 12, 17, 10)
    ok = _record(key, at, upstream_request_id="ok")
    diff = _record(key, at, upstream_request_id="diff", completion_tokens=45)
    ours_only = _record(key, at, upstream_request_id="ours-only")
    not_sent = _record(key, at, upstream_request_id=None, outcome="queue_timeout")
    est = _record(key, at, upstream_request_id="est", usage_source="estimated", prompt_tokens=1500)
    details = rc.load_details(
        export_of(
            _detail("ok"),
            _detail("diff", completionTokens=30, thinkTokens=15),
            _detail("upstream-only"),
            _detail("est"),
        )
    )
    report = rc.reconcile(details, _views(key, ok, diff, ours_only, not_sent, est))
    assert report.matched == 3
    [(record, detail, problems)] = report.mismatches
    assert detail.request_id == "diff"
    assert problems == ["completion 45 != 30 (= completionTokens + thinkTokens)"]
    assert [r.upstream_request_id for r in report.only_ours] == ["ours-only"]
    assert [d.request_id for d in report.only_upstream] == ["upstream-only"]
    [(estimated, matched)] = report.estimated
    assert estimated.upstream_request_id == "est" and matched is not None
    assert not report.clean
    text = rc.format_report(report, at, at)
    assert "upstream=1830/30" in text and "estimated=1500/30" in text


def test_reconcile_script_end_to_end(
    db: Db, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = db.issue_key()
    _insert(
        db,
        _record(key, utc(2026, 12, 17, 10), upstream_request_id="match"),
        _record(key, utc(2026, 12, 16, 10), upstream_request_id="outside-window"),
    )
    export = tmp_path / "detail.json"
    export.write_text(json.dumps(export_of(_detail("match"))), encoding="utf-8")
    assert asyncio.run(rc.main_async([str(export)], database_url=db.url)) == 0
    out = capsys.readouterr().out
    assert "matched: 1  mismatches: 0  only ours: 0  only upstream: 0" in out

    export.write_text(json.dumps(export_of(_detail("match", promptTokens=1))), encoding="utf-8")
    argv = [str(export), "--from", "2026-12-16", "--to", "2026-12-17"]
    assert asyncio.run(rc.main_async(argv, database_url=db.url)) == 1
    out = capsys.readouterr().out
    assert "prompt 1830 != 1" in out and "outside-window" in out

    export.write_text("{}", encoding="utf-8")
    assert asyncio.run(rc.main_async([str(export)], database_url=db.url)) == 2


def test_reconcile_real_export(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    """The real export against matching records: one exact match, one token mismatch, one
    record of ours the upstream does not have."""
    key = db.issue_key()
    at = utc(2026, 12, 17, 6, 18, 25)
    _insert(
        db,
        _record(
            key, at, upstream_request_id="4a7b31ee-c4d8-9b00-bc59-2405ad019c33",
            prompt_tokens=31, cached_tokens=0, completion_tokens=30,
        ),
        _record(
            key, at, upstream_request_id="d007529e-4790-9017-9b04-7766d607a732",
            prompt_tokens=31, cached_tokens=0, completion_tokens=29,
        ),
        _record(key, at, upstream_request_id="not-upstream", needs_reconcile=True),
    )  # fmt: skip
    code = asyncio.run(rc.main_async([str(REAL_EXPORT)], database_url=db.url))
    out = capsys.readouterr().out
    assert code == 1
    assert "matched: 2  mismatches: 1  only ours: 1  only upstream: 0" in out
    assert "d007529e-4790-9017-9b04-7766d607a732" in out and "completion 29 != 30" in out
