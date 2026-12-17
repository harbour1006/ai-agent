"""Acceptance: the official OpenAI Python SDK works by changing only base_url and api_key."""

import openai
import pytest

from tests.conftest import PROMPT_TEXT, Gateway
from tests.fixtures import upstream as fx


def _client(gateway: Gateway) -> openai.OpenAI:
    return openai.OpenAI(base_url=f"{gateway.url}/v1", api_key=gateway.gateway_key, max_retries=0)


def test_sdk_non_stream(gateway: Gateway) -> None:
    completion = _client(gateway).chat.completions.create(
        model="deepseek-v4.1-flash", messages=[{"role": "user", "content": PROMPT_TEXT}]
    )
    expected = fx.nonstream_body()
    assert completion.choices[0].message.content == expected["choices"][0]["message"]["content"]
    assert completion.usage is not None
    assert completion.usage.completion_tokens == 50
    # Upstream extras survive untouched.
    assert completion.choices[0].message.model_extra["reasoning_content"] == "".join(
        fx.REASONING_PIECES
    )
    # Upstream-only fields are gone; id and model are the gateway's.
    assert "u_trace_id" not in completion.model_extra
    assert completion.id.startswith("chatcmpl-") and completion.id != fx.UPSTREAM_REQUEST_ID
    assert completion.model == "deepseek-v4.1-flash"


def test_sdk_stream(gateway: Gateway) -> None:
    stream = _client(gateway).chat.completions.create(
        model="deepseek-v4.1-flash",
        messages=[{"role": "user", "content": PROMPT_TEXT}],
        stream=True,
    )
    chunks = list(stream)
    assert len(chunks) == len(fx.stream_chunks())
    content = "".join(c.choices[0].delta.content or "" for c in chunks)
    reasoning = "".join(c.choices[0].delta.model_extra.get("reasoning_content", "") for c in chunks)
    assert content == "".join(fx.CONTENT_PIECES)
    assert reasoning == "".join(fx.REASONING_PIECES)
    assert chunks[-1].choices[0].finish_reason == "stop"
    assert chunks[-1].usage is not None
    assert (
        chunks[-1].usage.completion_tokens == fx.stream_chunks()[-1]["usage"]["completion_tokens"]
    )


def test_sdk_sees_openai_style_errors(gateway: Gateway) -> None:
    client = _client(gateway)
    with pytest.raises(openai.APIStatusError) as excinfo:
        client.chat.completions.create(
            model="fake-err_403_openai", messages=[{"role": "user", "content": "hi"}]
        )
    assert excinfo.value.status_code == 503
    assert "订购" not in str(excinfo.value)

    with pytest.raises(openai.RateLimitError):
        client.chat.completions.create(
            model="fake-err_429_spring", messages=[{"role": "user", "content": "hi"}]
        )

    bad = openai.OpenAI(base_url=f"{gateway.url}/v1", api_key="<API_KEY>", max_retries=0)
    with pytest.raises(openai.AuthenticationError):
        bad.chat.completions.create(
            model="deepseek-v4.1-flash", messages=[{"role": "user", "content": "hi"}]
        )
