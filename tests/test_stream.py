"""Streaming relay: chunk fidelity, no buffering, usage = last chunk, disconnects, stream errors."""

import json

import httpx

from tests.conftest import AccessLogs, FakeUpstream, Gateway, chat_body, sse_data_lines
from tests.fixtures import upstream as fx
from tests.test_proxy import assert_no_upstream_headers


def test_stream_relayed_byte_for_byte(gateway: Gateway, access_logs: AccessLogs) -> None:
    expected = b"".join(fx.stream_bytes(fx.stream_chunks()))
    with (
        gateway.client() as client,
        client.stream("POST", "/v1/chat/completions", json=chat_body(stream=True)) as response,
    ):
        raw = response.read()
    assert response.status_code == 200
    assert raw == expected
    assert sse_data_lines(raw)[-1] == "[DONE]"
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert_no_upstream_headers(response)

    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "completed"
    assert log["upstream_request_id"] == fx.UPSTREAM_REQUEST_ID


def test_stream_log_usage_is_last_chunk_not_sum(gateway: Gateway, access_logs: AccessLogs) -> None:
    chunks = fx.stream_chunks()
    with (
        gateway.client() as client,
        client.stream("POST", "/v1/chat/completions", json=chat_body(stream=True)) as response,
    ):
        response.read()
    _, log = access_logs.wait(response.headers["x-request-id"])

    last = chunks[-1]["usage"]
    summed = sum(c["usage"]["completion_tokens"] for c in chunks)
    assert summed != last["completion_tokens"]
    assert log["usage"] == {
        "prompt_tokens": last["prompt_tokens"],
        "completion_tokens": last["completion_tokens"],
        "reasoning_tokens": last["completion_tokens_details"]["reasoning_tokens"],
        "cached_tokens": 0,
        "total_tokens": last["total_tokens"],
    }
    assert log["usage"]["completion_tokens"] != summed
    assert log["finish_reason"] == "stop"
    assert log["response_model"] == fx.MODEL
    assert isinstance(log["ttfb_ms"], int)


def test_first_chunk_is_not_buffered(gateway: Gateway, fake_upstream: FakeUpstream) -> None:
    state = fake_upstream.state
    first = fx.stream_bytes(fx.stream_chunks())[0]
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model="fake-gated_stream", stream=True)
        ) as response,
    ):
        received = b""
        iterator = response.iter_raw()
        while len(received) < len(first):
            received += next(iterator)
        # The upstream is still blocked on the gate, yet the client already has chunk 1.
        assert received == first
        assert not state.finished.is_set()
        state.gate.set()
        rest = b"".join(iterator)
    assert received + rest == b"".join(fx.stream_bytes(fx.stream_chunks()))
    assert state.finished.wait(5)


def test_client_disconnect_cancels_upstream(
    gateway: Gateway, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    state = fake_upstream.state
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model="fake-slow_stream", stream=True)
        ) as response,
    ):
        request_id = response.headers["x-request-id"]
        lines = response.iter_lines()
        seen = [line for line, _ in zip(lines, range(6), strict=False)]
        assert any(line.startswith("data: ") for line in seen)
        # Leaving the block closes the connection mid-stream.

    assert state.cancelled.wait(5), "upstream connection was not cancelled"
    assert not state.finished.is_set()

    record, log = access_logs.wait(request_id)
    assert log["outcome"] == "client_disconnected"
    assert log["error"] == "client_disconnected"
    assert record.levelname == "WARNING"
    usage = log["usage"]
    # Last cumulative usage seen before the disconnect (never a running sum).
    assert usage["prompt_tokens"] == fx.PROMPT_TOKENS
    assert usage["total_tokens"] == fx.PROMPT_TOKENS + usage["completion_tokens"]
    assert 1 <= usage["completion_tokens"] < 200


def test_client_disconnect_before_upstream_answers(
    gateway: Gateway, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    fake_upstream.state.slow_seconds = 5.0
    with gateway.client(timeout=httpx.Timeout(10, read=0.3)) as client:
        try:
            client.post("/v1/chat/completions", json=chat_body(model="fake-slow_response"))
        except httpx.ReadTimeout:
            pass  # client gives up and disconnects
        else:
            raise AssertionError("expected the client to time out")

    # No x-request-id on the client side here: the response never arrived.
    _, log = access_logs.wait()
    assert log["outcome"] == "client_disconnected"
    assert log["status"] == 499
    assert fake_upstream.state.cancelled.wait(5), "upstream request was not cancelled"
    assert not fake_upstream.state.finished.is_set()


def test_upstream_abort_mid_stream_ends_stream_and_logs(
    gateway: Gateway, access_logs: AccessLogs
) -> None:
    parts = fx.stream_bytes(fx.stream_chunks())
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model="fake-abort_stream", stream=True)
        ) as response,
    ):
        raw = response.read()
    assert response.status_code == 200
    # Upstream bytes unchanged, then our error event and [DONE] (STAGE-2-TASKS.md).
    upstream_part = b"".join(parts[:3])
    assert raw.startswith(upstream_part)
    assert_error_tail(raw[len(upstream_part) :], "upstream_stream_error")
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "upstream_stream_error"
    assert log["usage"] is not None
    assert log["usage"]["completion_tokens"] == fx.stream_chunks()[2]["usage"]["completion_tokens"]


def test_stream_idle_timeout(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    gateway = gateway_factory(stream_idle_timeout=0.3)
    fake_upstream.state.slow_seconds = 3.0
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model="fake-idle_stream", stream=True)
        ) as response,
    ):
        raw = response.read()
    first = fx.stream_bytes(fx.stream_chunks())[0]
    assert raw.startswith(first)
    assert_error_tail(raw[len(first) :], "upstream_timeout")
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "upstream_idle_timeout"
    assert fake_upstream.state.cancelled.wait(5)


def test_bad_usage_chunks_do_not_affect_forwarding(
    gateway: Gateway, access_logs: AccessLogs
) -> None:
    chunks = fx.stream_chunks()
    parts = fx.stream_bytes(chunks)
    broken = dict(chunks[1], usage="not-an-object")
    bad = [b"data: {this is not json\n\n", fx.sse_event(broken), b": keep-alive comment\n\n"]
    expected = b"".join(parts[:2] + bad + parts[2:])

    with (
        gateway.client() as client,
        client.stream(
            "POST",
            "/v1/chat/completions",
            json=chat_body(model="fake-bad_usage_stream", stream=True),
        ) as response,
    ):
        raw = response.read()
    assert raw == expected
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "completed"
    assert log["usage"]["completion_tokens"] == chunks[-1]["usage"]["completion_tokens"]
    assert any(r.name == "gateway.usage" for r in access_logs._caplog.records)


def test_stream_chunks_parse_like_upstream(gateway: Gateway) -> None:
    with (
        gateway.client() as client,
        client.stream("POST", "/v1/chat/completions", json=chat_body(stream=True)) as response,
    ):
        data = sse_data_lines(response.read())
    assert [json.loads(d) for d in data[:-1]] == fx.stream_chunks()


def assert_error_tail(tail: bytes, code: str) -> None:
    """The gateway appends exactly one OpenAI-style error event and [DONE] to a failed stream."""
    assert tail.endswith(b"\n\ndata: [DONE]\n\n"), tail
    events = [e for e in tail.split(b"\n\n") if e.strip()]
    assert len(events) == 2 and events[0].startswith(b"data: {")
    error = json.loads(events[0][len(b"data: ") :])["error"]
    assert error["code"] == code and error["type"] == "api_error" and error["message"]


def test_abort_mid_event_error_starts_on_a_fresh_event(
    gateway: Gateway, access_logs: AccessLogs
) -> None:
    parts = fx.stream_bytes(fx.stream_chunks())
    with (
        gateway.client() as client,
        client.stream(
            "POST",
            "/v1/chat/completions",
            json=chat_body(model="fake-abort_mid_event", stream=True),
        ) as response,
    ):
        raw = response.read()
    upstream_part = parts[0] + parts[1][:20]
    assert raw.startswith(upstream_part)
    # The broken partial event is terminated before ours begins.
    assert raw[len(upstream_part) :].startswith(b"\n\ndata: {")
    assert_error_tail(raw[len(upstream_part) + 2 :], "upstream_stream_error")
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "upstream_stream_error"
