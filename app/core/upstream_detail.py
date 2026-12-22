"""API Explorer detail exports: legacy single-export parsing and certified day imports."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")


class InputError(ValueError):
    """Only static diagnostics: never quote export values, paths or underlying exceptions."""


@dataclass(frozen=True)
class UpstreamDetail:
    request_id: str
    prompt_tokens: int
    completion_tokens: int
    think_tokens: int
    cached_tokens: int
    start_time: datetime | None  # UTC
    inference_name: str | None
    status_code: str | None
    call_result: bool | None = None


def _int(value: object, name: str, strict: bool) -> int:
    if not strict and (value is None or value == ""):
        return 0
    if strict:
        if type(value) is not int or value < 0:
            raise InputError(f"{name}: expected a nonnegative integer")
        return value
    if not isinstance(value, bool):
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            pass
    raise InputError(f"{name}: not a number")


def parse_time(value: object) -> datetime | None:
    """Legacy formats: Beijing local time, ISO with offset, epoch seconds or ms."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, str):
            text = value.strip()
            if not text.isdigit():
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=BEIJING)
                return parsed.astimezone(UTC)
            value = int(text)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, UTC)
    except (ValueError, OverflowError, OSError):
        pass
    raise InputError("unsupported startTime")


def detail_items(data: object, *, expected_total: int | None = None) -> list[dict]:
    """Only body.data contains records; the outer requestId identifies the query."""
    if not isinstance(data, dict) or not isinstance(data.get("body"), dict):
        raise InputError("not a usage-detail export")
    if data.get("state") != "OK":
        raise InputError("invalid export state")
    items = data["body"].get("data")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise InputError("body.data must be a list of records")
    total = data["body"].get("total")
    if expected_total is not None:
        if set(data) - {"state", "requestId", "errorCode", "errorMessage", "body"} or set(
            data["body"]
        ) != {"data", "total"}:
            raise InputError("unexpected export metadata")
        if data.get("errorCode") is not None or data.get("errorMessage") is not None:
            raise InputError("export reports an error")
        if _int(total, "body.total", True) != expected_total:
            raise InputError("page total differs from manifest")
    elif total is not None and _int(total, "body.total", False) != len(items):
        raise InputError("this is one page of a larger result, export all pages")
    return items


def _detail(item: dict, day: date | None = None) -> UpstreamDetail:
    strict = day is not None
    request_id = item.get("requestId")
    if not isinstance(request_id, str) or not request_id:
        raise InputError("invalid requestId")
    model = item.get("inferenceName")
    status = item.get("statusCode")
    result = item.get("callResult")
    raw_time = item.get("startTime")
    start = parse_time(raw_time)
    if strict:
        if not isinstance(model, str) or not model:
            raise InputError("invalid inferenceName")
        if any(not s.isprintable() or s.strip() != s for s in (request_id, model)):
            raise InputError("invalid requestId or inferenceName")
        if type(status) is not int or not 100 <= status <= 599:
            raise InputError("invalid statusCode")
        if "callResult" in item and not isinstance(result, bool):
            raise InputError("invalid callResult")
        if not isinstance(raw_time, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?", raw_time
        ):
            raise InputError("invalid startTime")
        if start is None or start.astimezone(BEIJING).date() != day:
            raise InputError("startTime outside requested day")
        for name in ("totalTokens", "noThinkTokens", "cacheCreationInputTokens"):
            if name in item:
                _int(item[name], name, True)

    def tokens(name: str) -> int:
        return _int(item.get(name), name, strict)

    detail = UpstreamDetail(
        request_id=request_id,
        prompt_tokens=tokens("promptTokens"),
        completion_tokens=tokens("completionTokens"),
        think_tokens=tokens("thinkTokens"),
        cached_tokens=tokens("implicitlyCacheTokens") + tokens("explicitCacheTokens"),
        start_time=start,
        inference_name=model,
        status_code=None if status is None else str(status),
        call_result=result if strict else None,
    )
    if strict and detail.cached_tokens > detail.prompt_tokens:
        raise InputError("cached tokens exceed promptTokens")
    return detail


def _unique(details: list[UpstreamDetail]) -> None:
    if len({d.request_id for d in details}) != len(details):
        raise InputError("duplicate requestId in the export")


def load_details(data: object) -> list[UpstreamDetail]:
    details = [_detail(item) for item in detail_items(data)]
    if not details:
        raise InputError("the export contains no usage records (body.data is empty)")
    _unique(details)
    return details


def _object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise InputError("duplicate JSON field")
    return obj


def _read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise InputError("missing or unsafe import file")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)
    if not isinstance(data, dict):
        raise InputError("expected JSON object")
    return data


def _parse_manifest(day: date, manifest: dict, single: Path | None = None) -> tuple[int, list[str]]:
    if (
        set(manifest) != {"date", "scope", "complete", "total", "pages"}
        or manifest["date"] != day.isoformat()
        or manifest["scope"] != "all"
        or manifest["complete"] is not True
    ):
        raise InputError("expected complete all-day manifest for requested date")
    total = _int(manifest["total"], "manifest.total", True)
    pages = manifest["pages"]
    if not isinstance(pages, list) or not pages:
        raise InputError("manifest must list at least one page")
    if single is not None and pages != [single.name]:
        raise InputError("single file must be the only manifest page")
    seen = set()
    for name in pages:
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.json", name)
            or name == "manifest.json"
            or name in seen
        ):
            raise InputError("unsafe or repeated page name")
        seen.add(name)
    return total, pages


def _collect_details(day: date, total: int, pages: list[str], page_data) -> list[UpstreamDetail]:
    details = []
    for name in pages:
        items = detail_items(page_data(name), expected_total=total)
        if not items and (total or len(pages) != 1):
            raise InputError("unexpected empty page")
        details.extend(_detail(item, day) for item in items)
    _unique(details)
    if len(details) != total:
        raise InputError("record count differs from manifest total")
    return details


def _pages(day: date, folder: Path, single: Path | None) -> list[UpstreamDetail]:
    if folder.is_symlink():
        raise InputError("unsafe import directory")
    manifest = _read(folder / "manifest.json")
    total, pages = _parse_manifest(day, manifest, single)
    return _collect_details(day, total, pages, lambda name: _read(folder / name))


def _read_text(text: str) -> dict:
    try:
        data = json.loads(text, object_pairs_hook=_object)
    except InputError:
        raise
    except (ValueError, RecursionError):
        raise InputError("unreadable or malformed day export") from None
    if not isinstance(data, dict):
        raise InputError("expected JSON object")
    return data


def load_day_upload(
    day: date, manifest_text: str, page_texts: dict[str, str]
) -> tuple[list[UpstreamDetail], str]:
    """Parse a web upload in memory with the same rules and digest as the daily CLI."""
    try:
        manifest = _read_text(manifest_text)
        total, pages = _parse_manifest(day, manifest)
        if set(page_texts) != set(pages):
            raise InputError("uploaded pages differ from manifest")
        details = _collect_details(day, total, pages, lambda name: _read_text(page_texts[name]))
    except InputError:
        raise
    except (OSError, ValueError, OverflowError, RecursionError):
        raise InputError("unreadable or malformed day export") from None
    rows = [asdict(d) for d in sorted(details, key=lambda d: d.request_id)]
    canonical = json.dumps(
        [day.isoformat(), rows], default=datetime.isoformat, sort_keys=True, separators=(",", ":")
    )
    return details, hashlib.sha256(canonical.encode()).hexdigest()


def load_day(
    day: date, folder: Path, single: Path | None = None
) -> tuple[list[UpstreamDetail], str]:
    """Read a day directory (or single's parent). Publish manifest.json last.

    Digest normalized reconciliation fields, independent of pagination, row order,
    API Explorer query IDs, filenames and private metadata.
    """
    try:
        details = _pages(day, single.parent if single is not None else folder, single)
    except InputError:
        raise
    except (OSError, ValueError, OverflowError, RecursionError):
        raise InputError("unreadable or malformed day export") from None
    rows = [asdict(d) for d in sorted(details, key=lambda d: d.request_id)]
    canonical = json.dumps(
        [day.isoformat(), rows], default=datetime.isoformat, sort_keys=True, separators=(",", ":")
    )
    return details, hashlib.sha256(canonical.encode()).hexdigest()
