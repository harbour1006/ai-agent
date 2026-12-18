"""Full-day offline imports use the sanitized real API Explorer envelope."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.core.upstream_detail import InputError, load_day

DAY = date(2026, 12, 17)
SAMPLE = Path(__file__).parent / "fixtures/upstream_detail/detail_2026-12-17.json"


@pytest.fixture
def sample() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def publish(folder: Path, *exports: dict, **overrides: object) -> Path:
    pages = []
    for i, export in enumerate(exports, 1):
        pages.append(f"page-{i:03}.json")
        (folder / pages[-1]).write_text(json.dumps(export), encoding="utf-8")
    manifest = {
        "date": DAY.isoformat(),
        "scope": "all",
        "complete": True,
        "total": 2,
        "pages": pages,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest | overrides), encoding="utf-8")
    return folder / pages[0]


def test_real_sample_and_canonical_digest(tmp_path: Path, sample: dict) -> None:
    page = publish(tmp_path, sample)
    details, digest = load_day(DAY, tmp_path.parent, page)
    assert len(details) == 2
    assert re.fullmatch("[0-9a-f]{64}", digest)
    assert details[0].start_time == datetime(2026, 12, 17, 6, 18, 26, tzinfo=UTC)
    assert details[0].prompt_tokens == 31 and details[0].completion_tokens == 30
    assert details[0].status_code == "200" and details[0].call_result is True
    first, second = sample["body"]["data"]
    first["apiKeyName"] = "private-metadata"
    sample["requestId"] = "another-query"
    pages = [{**sample, "body": {"data": [row], "total": 2}} for row in (second, first)]
    publish(tmp_path, *pages)
    assert load_day(DAY, tmp_path)[1] == digest
    with pytest.raises(InputError):
        load_day(DAY, tmp_path, page)
    first["thinkTokens"] += 1
    publish(tmp_path, *pages)
    assert load_day(DAY, tmp_path)[1] != digest
    second["requestId"] = first["requestId"]
    publish(tmp_path, *pages)
    with pytest.raises(InputError, match="duplicate") as error:
        load_day(DAY, tmp_path)
    assert first["requestId"] not in str(error.value)


def test_empty_day_needs_manifest_and_page(tmp_path: Path, sample: dict) -> None:
    sample["body"] = {"data": [], "total": 0}
    page = publish(tmp_path, sample, total=0)
    assert load_day(DAY, tmp_path)[0] == []
    with pytest.raises(InputError):
        load_day(date(2026, 12, 18), tmp_path)
    page.unlink()
    with pytest.raises(InputError):
        load_day(DAY, tmp_path)
    publish(tmp_path, sample, total=0, pages=[])
    with pytest.raises(InputError):
        load_day(DAY, tmp_path)


def test_filtered_sample_not_a_day(tmp_path: Path, sample: dict) -> None:
    sample["body"]["data"].pop()
    sample["body"]["total"] = 1
    page = tmp_path / "detail.json"
    page.write_text(json.dumps(sample), encoding="utf-8")
    with pytest.raises(InputError):
        load_day(DAY, tmp_path, page)
    publish(tmp_path, sample, total=1)
    with pytest.raises(InputError):
        load_day(DAY, tmp_path, page)


@pytest.mark.parametrize(
    "overrides",
    [
        {"date": None},
        {"scope": "filtered"},
        {"requestId": "private"},
        {"complete": 1},
        {"complete": False},
        {"total": "2"},
        {"total": True},
        {"total": 1},
        {"total": -1},
        {"pages": ["page-001.json", "missing.json"]},
        {"pages": ["page-001.json"] * 2},
        {"pages": ["../private.json"]},
        {"pages": ["/private.json"]},
        {"pages": ["manifest.json"]},
    ],
)
def test_manifest_validation(tmp_path: Path, sample: dict, overrides: dict) -> None:
    publish(tmp_path, sample, **overrides)
    with pytest.raises(InputError) as error:
        load_day(DAY, tmp_path)
    assert "private" not in str(error.value)


def test_malformed_page_and_symlink(tmp_path: Path, sample: dict) -> None:
    page = publish(tmp_path, sample)
    for content in (b"private", b"\xff", b'{"private":1,"private":2}'):
        page.write_bytes(content)
        with pytest.raises(InputError) as error:
            load_day(DAY, tmp_path)
        assert "private" not in str(error.value)
    page.unlink()
    page.symlink_to(SAMPLE)
    with pytest.raises(InputError):
        load_day(DAY, tmp_path)


@pytest.mark.parametrize(
    "field,value",
    [
        ("state", "private"),
        ("errorCode", "private"),
        ("errorMessage", "private"),
        ("body", {"total": 2, "data": []}),
        ("body", {"data": []}),
        ("body", None),
    ],
)
def test_bad_envelope(tmp_path: Path, sample: dict, field: str, value: object) -> None:
    sample[field] = value
    publish(tmp_path, sample)
    with pytest.raises(InputError) as error:
        load_day(DAY, tmp_path)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "field",
    [
        "promptTokens",
        "completionTokens",
        "thinkTokens",
        "implicitlyCacheTokens",
        "explicitCacheTokens",
    ],
)
@pytest.mark.parametrize("value", [None, False, -1, 1.25, "1", "private", "missing"])
def test_invalid_token(tmp_path: Path, sample: dict, field: str, value: object) -> None:
    row = sample["body"]["data"][0]
    if value == "missing":
        del row[field]
    else:
        row[field] = value
    publish(tmp_path, sample)
    with pytest.raises(InputError) as error:
        load_day(DAY, tmp_path)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("startTime", "2026-12-16 23:59:59"),
        ("startTime", "2026-12-17T16:00:00Z"),
        ("startTime", None),
        ("startTime", "2026-12-17"),
        ("startTime", "private"),
        ("requestId", " "),
        ("requestId", None),
        ("inferenceName", []),
        ("inferenceName", ""),
        ("statusCode", True),
        ("statusCode", None),
        ("callResult", 1),
        ("explicitCacheTokens", 32),
    ],
)
def test_invalid_row(tmp_path: Path, sample: dict, field: str, value: object) -> None:
    sample["body"]["data"][0][field] = value
    publish(tmp_path, sample)
    with pytest.raises(InputError) as error:
        load_day(DAY, tmp_path)
    assert "private" not in str(error.value)


def test_day_boundaries_and_missing_row(tmp_path: Path, sample: dict) -> None:
    first, second = sample["body"]["data"]
    first.update(startTime="2026-12-17 00:00:00", implicitlyCacheTokens=10, explicitCacheTokens=21)
    second["startTime"] = "2026-12-17T15:59:59Z"
    publish(tmp_path, sample)
    rows, _ = load_day(DAY, tmp_path)
    assert rows[0].cached_tokens == 31
    assert rows[0].start_time == datetime(2026, 12, 16, 16, tzinfo=UTC)
    sample["body"]["data"].pop()
    publish(tmp_path, sample)
    with pytest.raises(InputError, match="count"):
        load_day(DAY, tmp_path)
