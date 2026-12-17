"""Reconcile usage_records against an upstream usage-detail export (STAGE-3-TASKS.md T3.7).

    uv run python scripts/reconcile.py <detail.json> [--from 2026-12-17 --to 2026-12-17]

Input: the response body of the upstream usage-detail API (UPSTREAM_NOTES §9) as exported by
the owner from API Explorer. Credentials (AK/SK) are not handled here. Reads DATABASE_URL.

Matching is by requestId = usage_records.upstream_request_id (the raw upstream x-request-id,
UPSTREAM_NOTES E1). Reported:
- token mismatches (prompt, completion, cached);
- records only on our side / only upstream;
- every estimated record of ours (with the upstream numbers when matched: estimation error).
Times are converted to UTC before any comparison. The window defaults to the export's own time
span (±10 minutes); --from/--to (Beijing calendar days, inclusive) override it.

Input format [measured, real export 2026-12-17, docs/DECISIONS.md D-044]:

    {"requestId": "<id of the API call itself>", "state": "OK", "errorCode": null,
     "errorMessage": null, "body": {"data": [<detail>, ...], "total": <n>}}

The envelope's own "requestId" is NOT a usage record. Records are body.data[]; state must be
"OK"; total must equal len(data) (otherwise the export is one page of several: export them all).
startTime is "yyyy-MM-dd HH:mm:ss" in Beijing time (ISO 8601 with offset and epoch seconds /
milliseconds are also accepted). Token fields may be numbers or numeric strings.
Exit code: 0 when nothing needs attention, 1 otherwise, 2 on unusable input.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import DatabaseSettings  # noqa: E402
from app.db.models import USAGE_ESTIMATED, UsageRecord  # noqa: E402
from app.db.repo import Repository  # noqa: E402
from app.db.session import create_engine, create_session_factory  # noqa: E402
from scripts.gwctl import beijing_day_range  # noqa: E402

BEIJING = ZoneInfo("Asia/Shanghai")
WINDOW_PADDING = timedelta(minutes=10)


class InputError(ValueError):
    pass


@dataclass(frozen=True)
class UpstreamDetail:
    request_id: str
    prompt_tokens: int
    completion_tokens: int
    think_tokens: int
    cached_tokens: int  # implicitlyCacheTokens + explicitCacheTokens
    start_time: datetime | None  # UTC
    inference_name: str | None
    status_code: str | None


def _int(value: object, name: str) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise InputError(f"{name}: not a number")
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise InputError(f"{name}: not a number: {value!r}") from exc


def parse_time(value: object) -> datetime | None:
    """Any supported time representation -> aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, UTC)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return parse_time(int(text))
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise InputError(f"unsupported time: {value!r}") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=BEIJING)  # upstream console times: Beijing
        return parsed.astimezone(UTC)
    raise InputError(f"unsupported time: {value!r}")


def detail_items(data: object) -> list[dict]:
    """The usage records of an export (see the module docstring for the format)."""
    if not isinstance(data, dict) or not isinstance(data.get("body"), dict):
        raise InputError('not a usage-detail export: expected {"state", "body": {"data", ...}}')
    if data.get("state") != "OK":
        raise InputError(
            f"the export reports state={data.get('state')!r}, errorCode={data.get('errorCode')!r}"
        )
    items = data["body"].get("data")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise InputError("body.data must be a list of records")
    total = data["body"].get("total")
    if total is not None and _int(total, "body.total") != len(items):
        raise InputError(
            f"body.total is {total} but the file has {len(items)} records: "
            "this is one page of a larger result, export all pages"
        )
    return items


def load_details(data: object) -> list[UpstreamDetail]:
    details = []
    for item in detail_items(data):
        request_id = item.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            raise InputError(f"invalid requestId: {request_id!r}")
        details.append(
            UpstreamDetail(
                request_id=request_id,
                prompt_tokens=_int(item.get("promptTokens"), "promptTokens"),
                completion_tokens=_int(item.get("completionTokens"), "completionTokens"),
                think_tokens=_int(item.get("thinkTokens"), "thinkTokens"),
                cached_tokens=_int(item.get("implicitlyCacheTokens"), "implicitlyCacheTokens")
                + _int(item.get("explicitCacheTokens"), "explicitCacheTokens"),
                start_time=parse_time(item.get("startTime")),
                inference_name=item.get("inferenceName"),
                status_code=None if item.get("statusCode") is None else str(item["statusCode"]),
            )
        )
    if not details:
        raise InputError("the export contains no usage records (body.data is empty)")
    duplicates = sorted(
        {d.request_id for d in details if [x.request_id for x in details].count(d.request_id) > 1}
    )
    if duplicates:
        raise InputError(f"duplicate requestId in the export: {duplicates[:5]}")
    return details


@dataclass
class Report:
    mismatches: list[tuple[UsageRecord, UpstreamDetail, list[str]]] = field(default_factory=list)
    only_ours: list[UsageRecord] = field(default_factory=list)
    only_upstream: list[UpstreamDetail] = field(default_factory=list)
    estimated: list[tuple[UsageRecord, UpstreamDetail | None]] = field(default_factory=list)
    matched: int = 0

    @property
    def clean(self) -> bool:
        return not (self.mismatches or self.only_ours or self.only_upstream or self.estimated)


def reconcile(details: Sequence[UpstreamDetail], records: Sequence[UsageRecord]) -> Report:
    report = Report()
    upstream = {d.request_id: d for d in details}
    ours = {r.upstream_request_id: r for r in records if r.upstream_request_id}
    for record in records:
        detail = upstream.get(record.upstream_request_id or "")
        if record.usage_source == USAGE_ESTIMATED:
            report.estimated.append((record, detail))
        if detail is None:
            # Never reached the upstream (no upstream id) and nothing to check: skip.
            if record.upstream_request_id or record.needs_reconcile:
                report.only_ours.append(record)
            continue
        report.matched += 1
        if record.usage_source == USAGE_ESTIMATED:
            continue  # listed above with the upstream numbers
        problems = []
        if record.prompt_tokens != detail.prompt_tokens:
            problems.append(f"prompt {record.prompt_tokens} != {detail.prompt_tokens}")
        if record.completion_tokens != detail.completion_tokens:
            note = ""
            if record.completion_tokens == detail.completion_tokens + detail.think_tokens:
                note = " (= completionTokens + thinkTokens)"
            problems.append(
                f"completion {record.completion_tokens} != {detail.completion_tokens}{note}"
            )
        if record.cached_tokens != detail.cached_tokens:
            problems.append(f"cached {record.cached_tokens} != {detail.cached_tokens}")
        if problems:
            report.mismatches.append((record, detail, problems))
    report.only_upstream = [d for d in details if d.request_id not in ours]
    return report


def detail_window(details: Sequence[UpstreamDetail]) -> tuple[datetime, datetime]:
    times = [d.start_time for d in details if d.start_time is not None]
    if not times:
        raise InputError("no startTime in the export: pass --from/--to")
    return min(times) - WINDOW_PADDING, max(times) + WINDOW_PADDING


def format_report(report: Report, start: datetime, end: datetime) -> str:
    lines = [
        f"window (UTC): {start.isoformat()} .. {end.isoformat()}",
        f"matched: {report.matched}  mismatches: {len(report.mismatches)}  "
        f"only ours: {len(report.only_ours)}  only upstream: {len(report.only_upstream)}  "
        f"estimated: {len(report.estimated)}",
    ]
    if report.mismatches:
        lines.append("\n[token mismatches]")
        for record, detail, problems in report.mismatches:
            lines.append(f"  {detail.request_id}  ours={record.request_id}  {'; '.join(problems)}")
    if report.only_ours:
        lines.append("\n[only in usage_records]")
        for r in report.only_ours:
            lines.append(
                f"  ours={r.request_id}  upstream_id={r.upstream_request_id or '-'}  "
                f"outcome={r.outcome}  started={r.started_at.isoformat()}  "
                f"tokens={r.prompt_tokens}/{r.completion_tokens}  amount={r.amount}"
            )
    if report.only_upstream:
        lines.append("\n[only in upstream detail]")
        for d in report.only_upstream:
            started = d.start_time.isoformat() if d.start_time else "-"
            lines.append(
                f"  {d.request_id}  started={started}  model={d.inference_name}  "
                f"status={d.status_code}  tokens={d.prompt_tokens}/{d.completion_tokens}"
            )
    if report.estimated:
        lines.append("\n[estimated records] (ours estimated -> upstream)")
        for r, d in report.estimated:
            upstream = f"{d.prompt_tokens}/{d.completion_tokens}" if d else "no upstream match"
            lines.append(
                f"  ours={r.request_id}  upstream_id={r.upstream_request_id or '-'}  "
                f"outcome={r.outcome}  estimated={r.prompt_tokens}/{r.completion_tokens}  "
                f"upstream={upstream}  amount={r.amount}"
            )
    return "\n".join(lines)


def _beijing_date(value: str) -> date:
    return date.fromisoformat(value)


async def main_async(argv: list[str] | None = None, database_url: str | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile usage_records with upstream detail")
    parser.add_argument("detail_json", type=Path)
    parser.add_argument("--from", dest="date_from", type=_beijing_date)
    parser.add_argument("--to", dest="date_to", type=_beijing_date)
    args = parser.parse_args(argv)
    try:
        details = load_details(json.loads(args.detail_json.read_text(encoding="utf-8")))
        if args.date_from and args.date_to:
            start, end = beijing_day_range(args.date_from, args.date_to)
        elif args.date_from or args.date_to:
            raise InputError("--from and --to go together")
        else:
            start, end = detail_window(details)
    except (InputError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    url = database_url or DatabaseSettings().database_url.get_secret_value()  # type: ignore[call-arg]
    engine = create_engine(url)
    try:
        records = await Repository(create_session_factory(engine)).usage_records(
            start=start, end=end
        )
    finally:
        await engine.dispose()
    in_window = [d for d in details if d.start_time is None or start <= d.start_time < end]
    report = reconcile(in_window, records)
    print(format_report(report, start, end))
    return 0 if report.clean else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
