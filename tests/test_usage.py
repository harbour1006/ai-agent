"""Usage extraction. Red line: streaming usage = last chunk's cumulative usage, never a sum."""

import json
import logging

import pytest

from app.core.usage import SSEUsageTracker, info_from_json_body, normalize_usage
from tests.fixtures import upstream as fx


def _stream_payload() -> tuple[list[dict], bytes]:
    chunks = fx.stream_chunks()
    return chunks, b"".join(fx.stream_bytes(chunks))


def test_stream_usage_is_last_chunk_not_sum() -> None:
    chunks, raw = _stream_payload()
    tracker = SSEUsageTracker("req_test")
    tracker.feed(raw)

    last = chunks[-1]["usage"]
    summed_completion = sum(c["usage"]["completion_tokens"] for c in chunks)
    summed_prompt = sum(c["usage"]["prompt_tokens"] for c in chunks)
    # The fixture is built so that a sum would be visibly wrong.
    assert summed_completion != last["completion_tokens"]

    assert tracker.usage == last
    assert tracker.normalized_usage == {
        "prompt_tokens": fx.PROMPT_TOKENS,
        "completion_tokens": last["completion_tokens"],
        "reasoning_tokens": last["completion_tokens_details"]["reasoning_tokens"],
        "cached_tokens": 0,
        "total_tokens": fx.PROMPT_TOKENS + last["completion_tokens"],
    }
    assert tracker.normalized_usage["prompt_tokens"] != summed_prompt
    assert tracker.done is True
    assert tracker.finish_reason == "stop"
    assert tracker.response_model == fx.MODEL


@pytest.mark.parametrize("piece_size", [1, 3, 7, 64, 100_000])
def test_stream_usage_independent_of_network_chunking(piece_size: int) -> None:
    chunks, raw = _stream_payload()
    tracker = SSEUsageTracker("req_test")
    for i in range(0, len(raw), piece_size):
        tracker.feed(raw[i : i + piece_size])
    assert tracker.usage == chunks[-1]["usage"]
    assert tracker.done is True


def test_stream_usage_handles_crlf_framing() -> None:
    chunks, raw = _stream_payload()
    tracker = SSEUsageTracker("req_test")
    tracker.feed(raw.replace(b"\n", b"\r\n"))
    assert tracker.usage == chunks[-1]["usage"]


def test_stream_interrupted_keeps_last_seen_usage() -> None:
    chunks = fx.stream_chunks()
    tracker = SSEUsageTracker("req_test")
    for part in fx.stream_bytes(chunks)[:4]:
        tracker.feed(part)
    tracker.feed(b'data: {"choices":[{"delta":')  # cut mid-chunk
    assert tracker.usage == chunks[3]["usage"]
    assert tracker.done is False
    assert tracker.finish_reason is None


def test_stream_chunk_without_usage_keeps_previous() -> None:
    chunks = fx.stream_chunks()
    tracker = SSEUsageTracker("req_test")
    tracker.feed(fx.sse_event(chunks[2]))
    tracker.feed(fx.sse_event({k: v for k, v in chunks[3].items() if k != "usage"}))
    tracker.feed(fx.sse_event(dict(chunks[3], usage=None)))
    assert tracker.usage == chunks[2]["usage"]


def test_stream_missing_usage_everywhere() -> None:
    tracker = SSEUsageTracker("req_test")
    for chunk in fx.stream_chunks():
        tracker.feed(fx.sse_event({k: v for k, v in chunk.items() if k != "usage"}))
    tracker.feed(fx.SSE_DONE)
    assert tracker.usage is None
    assert tracker.normalized_usage is None


def test_stream_garbage_never_raises_and_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="gateway.usage")
    chunks = fx.stream_chunks()
    tracker = SSEUsageTracker("req_test")
    for junk in (b"data: {not json\n\n", b"data: [1,2]\n\n", b"\xff\xfe\n", b"event: x\n\n"):
        tracker.feed(junk)
    tracker.feed(fx.sse_event(chunks[-1]))
    tracker.feed(b"data: {still not json\n\n")
    assert tracker.usage == chunks[-1]["usage"]
    warnings = [r for r in caplog.records if r.name == "gateway.usage"]
    assert len(warnings) == 1


def test_stream_unterminated_huge_line_is_dropped() -> None:
    tracker = SSEUsageTracker("req_test")
    tracker.feed(b"data: " + b"x" * (2 * 1024 * 1024))
    tracker.feed(b"\n\n")
    chunk = fx.stream_chunks()[0]
    tracker.feed(fx.sse_event(chunk))
    assert tracker.usage == chunk["usage"]


def test_normalize_usage_zero_tokens() -> None:
    assert normalize_usage({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}) == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "reasoning_tokens": None,
        "cached_tokens": 0,  # no cache field at all -> 0
        "total_tokens": 0,
    }


def test_normalize_usage_huge_tokens() -> None:
    huge = 10**15
    usage = normalize_usage(
        {
            "prompt_tokens": huge,
            "completion_tokens": huge,
            "total_tokens": 2 * huge,
            "completion_tokens_details": {"reasoning_tokens": huge},
            "prompt_tokens_details": {"cached_tokens": huge},
        }
    )
    assert usage == {
        "prompt_tokens": huge,
        "completion_tokens": huge,
        "reasoning_tokens": huge,
        "cached_tokens": huge,
        "total_tokens": 2 * huge,
    }


def test_normalize_usage_cached_tokens() -> None:
    usage = normalize_usage({"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 64}})
    assert usage is not None
    assert usage["cached_tokens"] == 64


def test_normalize_usage_rejects_odd_types() -> None:
    usage = normalize_usage(
        {
            "prompt_tokens": "37",
            "completion_tokens": True,
            "total_tokens": 1.5,
            "completion_tokens_details": "x",
            "prompt_tokens_details": None,
        }
    )
    assert usage == {
        **dict.fromkeys(["prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"]),
        "cached_tokens": 0,
    }
    assert normalize_usage("nope") is None
    assert normalize_usage(None) is None


def test_nonstream_usage() -> None:
    body = fx.nonstream_body()
    info = info_from_json_body(json.dumps(body).encode(), "req_test")
    assert info.usage == body["usage"]
    assert info.normalized_usage == {
        "prompt_tokens": 37,
        "completion_tokens": 50,
        "reasoning_tokens": 30,
        "cached_tokens": 0,
        "total_tokens": 87,
    }
    assert info.finish_reason == "stop"
    assert info.response_model == fx.MODEL


def test_nonstream_missing_usage_and_bad_json() -> None:
    body = fx.nonstream_body()
    del body["usage"]
    assert info_from_json_body(json.dumps(body).encode(), "req_test").usage is None
    assert info_from_json_body(b"<html>", "req_test").usage is None


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_cache_hit_tokens": 5, "prompt_tokens_details": {"cached_tokens": 9}}, 5),
        ({"prompt_cache_hit_tokens": 0, "prompt_tokens_details": {"cached_tokens": 9}}, 0),
        ({"prompt_tokens_details": {"cached_tokens": 9}}, 9),
        ({"prompt_cache_hit_tokens": "5", "prompt_tokens_details": {"cached_tokens": 9}}, 9),
        ({"prompt_tokens_details": {"cache_read_input_tokens": 7}}, 0),
        ({"prompt_tokens": 10}, 0),
    ],
)
def test_cached_tokens_precedence(usage: dict, expected: int) -> None:
    normalized = normalize_usage(usage)
    assert normalized is not None
    assert normalized["cached_tokens"] == expected


def test_stream_body_id_is_tracked() -> None:
    tracker = SSEUsageTracker("req_test")
    for part in fx.stream_bytes(fx.stream_chunks()):
        tracker.feed(part)
    assert tracker.body_id == fx.CHUNK_ID
