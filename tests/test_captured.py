"""Replay of the owner's real upstream captures (docs/captures/out_A..E).

Two response shapes exist (UPSTREAM_NOTES, two-shape comparison):
- A/B/C: every chunk carries cumulative usage; x-modelverse-request-id present.
- D/E:   deepseek-v4.1-flash-1017, usage only in a final chunk with "choices": [];
         no x-modelverse-request-id; "chatcmpl-" ids.
The fake upstream sends the captured bytes and headers unchanged.
"""

import openai
import pytest

from app.config import ModelConfig
from app.core.usage import SSEUsageTracker, info_from_json_body
from tests.conftest import TEST_PRICES, AccessLogs, Gateway, chat_body
from tests.fixtures import upstream as fx
from tests.test_proxy import assert_no_upstream_headers


def _assert_log_matches_capture(log: dict, name: str) -> None:
    cap = fx.CAPTURES[name]
    assert log["usage"] == cap.usage
    assert log["finish_reason"] == cap.finish_reason
    assert log["upstream_request_id"] == cap.upstream_request_id
    assert log["upstream_header_request_id"] == cap.header_request_id
    assert log["upstream_body_id"] == cap.body_id
    assert log["upstream_model_reported"] == cap.model
    assert log["response_model"] == cap.model


def _upstream_ids(name: str) -> list[str]:
    cap = fx.CAPTURES[name]
    return [cap.upstream_request_id, cap.header_request_id, cap.body_id]


@pytest.mark.parametrize("name", fx.CAPTURED_STREAMS)
def test_captured_stream_usage_is_last_usage_not_sum(name: str) -> None:
    chunks = fx.captured_chunks(name)
    with_usage = [c for c in chunks if isinstance(c.get("usage"), dict)]
    tracker = SSEUsageTracker("req_test")
    for event in fx.captured_events(name):
        tracker.feed(event)
    assert tracker.usage == with_usage[-1]["usage"]
    assert tracker.normalized_usage == fx.CAPTURES[name].usage
    assert tracker.finish_reason == fx.CAPTURES[name].finish_reason
    assert tracker.done is True
    if len(with_usage) > 1:  # old shape: a sum would be far off
        assert sum(c["usage"]["completion_tokens"] for c in with_usage) > 5 * 50


def test_new_shape_usage_only_in_final_empty_choices_chunk() -> None:
    chunks = fx.captured_chunks("captured_stream_d")
    assert [i for i, c in enumerate(chunks) if "usage" in c] == [len(chunks) - 1]
    assert chunks[-1]["choices"] == []
    assert "prompt_cache_hit_tokens" in chunks[-1]["usage"]


@pytest.mark.parametrize("name", fx.CAPTURED_NONSTREAMS)
def test_captured_nonstream_usage(name: str) -> None:
    info = info_from_json_body(fx.captured_body(name), "req_test")
    assert info.normalized_usage == fx.CAPTURES[name].usage
    assert info.body_id == fx.CAPTURES[name].body_id


@pytest.mark.parametrize("name", fx.CAPTURED_STREAMS)
def test_captured_stream_relayed_rewritten(
    name: str, gateway: Gateway, access_logs: AccessLogs
) -> None:
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model=f"fake-{name}", stream=True)
        ) as response,
    ):
        raw = response.read()
    assert response.status_code == 200
    rid = response.headers["x-request-id"]
    assert raw == fx.expected_stream(fx.captured_body(name), rid, f"fake-{name}")
    fx.assert_no_upstream_traces(raw, _upstream_ids(name))
    # Exactly the upstream value (no "; charset=utf-8" appended for the new shape).
    assert response.headers["content-type"] == fx.CAPTURES[name].headers["content-type"]
    assert_no_upstream_headers(response)
    for value in response.headers.values():
        assert fx.CAPTURES[name].header_request_id not in value

    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["outcome"] == "completed"
    _assert_log_matches_capture(log, name)


@pytest.mark.parametrize("name", fx.CAPTURED_NONSTREAMS)
def test_captured_nonstream_relayed_rewritten(
    name: str, gateway: Gateway, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model=f"fake-{name}"))
    assert response.status_code == 200
    rid = response.headers["x-request-id"]
    assert response.content == fx.expected_body(fx.captured_body(name), rid, f"fake-{name}")
    fx.assert_no_upstream_traces(response.content, _upstream_ids(name))
    assert response.headers["content-type"] == fx.CAPTURES[name].headers["content-type"]
    assert_no_upstream_headers(response)
    for value in response.headers.values():
        assert fx.CAPTURES[name].header_request_id not in value

    _, log = access_logs.wait(response.headers["x-request-id"])
    _assert_log_matches_capture(log, name)


@pytest.mark.parametrize("name", fx.CAPTURED_STREAMS)
def test_sdk_reads_captured_stream(name: str, gateway: Gateway) -> None:
    client = openai.OpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.gateway_key, max_retries=0)
    chunks = list(
        client.chat.completions.create(
            model=f"fake-{name}", messages=[{"role": "user", "content": "hi"}], stream=True
        )
    )
    assert len(chunks) == len(fx.captured_chunks(name))
    reasoning = "".join(
        (c.choices[0].delta.model_extra or {}).get("reasoning_content", "")
        for c in chunks
        if c.choices
    )
    assert reasoning
    finish = [
        c.choices[0].finish_reason for c in chunks if c.choices and c.choices[0].finish_reason
    ]
    assert finish == [fx.CAPTURES[name].finish_reason]
    usages = [c.usage for c in chunks if c.usage is not None]
    assert usages[-1].completion_tokens == fx.CAPTURES[name].usage["completion_tokens"]


@pytest.mark.parametrize("stream", [False, True])
def test_reported_1017_model_is_replaced_by_requested_name(
    stream: bool, gateway_factory, fake_upstream, access_logs: AccessLogs
) -> None:
    """Shape 2 answers "deepseek-v4.1-flash-1017"; the client sees the name it asked for."""
    name = "captured_stream_d" if stream else "captured_nonstream_e"
    url = f"{fake_upstream.url}/{name}/v1/chat/completions"
    gateway = gateway_factory(
        models=[ModelConfig(id="deepseek-v4.1-flash", upstream_url=url, **TEST_PRICES)]
    )
    client = openai.OpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.gateway_key, max_retries=0)
    kwargs = {"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hi"}]}
    if stream:
        raw = client.chat.completions.with_raw_response.create(**kwargs, stream=True)
        chunks = list(raw.parse())
        models = {c.model for c in chunks}
        ids = {c.id for c in chunks}
    else:
        raw = client.chat.completions.with_raw_response.create(**kwargs)
        completion = raw.parse()
        models, ids = {completion.model}, {completion.id}
    rid = raw.headers["x-request-id"]
    assert models == {"deepseek-v4.1-flash"}
    assert ids == {fx.completion_id_for(rid)}
    _, log = access_logs.wait(rid)
    # The log keeps the upstream originals.
    assert log["upstream_model_reported"] == "deepseek-v4.1-flash-1017"
    assert log["upstream_body_id"] == fx.CAPTURES[name].body_id
