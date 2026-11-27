"""Keys, prompts and model output never appear in responses or logs."""

import pytest

from tests.conftest import PROMPT_TEXT, AccessLogs, Gateway, chat_body
from tests.fixtures import upstream as fx

SCENARIOS = [
    ("deepseek-v4.1-flash", False),
    ("deepseek-v4.1-flash", True),
    ("fake-slow_stream", True),
    ("fake-bad_usage_stream", True),
    ("fake-abort_stream", True),
    ("fake-err_400_moma", False),
    ("fake-err_401_openai", False),
    ("fake-err_403_openai", True),
    ("fake-err_429_quota", False),
    ("fake-unreachable", False),
]


@pytest.mark.parametrize(("model", "stream"), SCENARIOS)
def test_no_secrets_prompts_or_output_in_logs(
    model: str, stream: bool, gateway: Gateway, access_logs: AccessLogs
) -> None:
    with (
        gateway.client() as client,
        client.stream(
            "POST", "/v1/chat/completions", json=chat_body(model=model, stream=stream)
        ) as response,
    ):
        # Read a little and stop early for the slow stream (exercises the disconnect path).
        if model == "fake-slow_stream":
            next(response.iter_raw())
            body = b""
        else:
            body = response.read()
    access_logs.wait(response.headers["x-request-id"])

    for secret in (gateway.upstream_key, gateway.gateway_key):
        assert secret not in body.decode()
        assert secret not in str(response.headers)

    logs = access_logs.all_text()
    assert logs  # something was logged
    forbidden = [gateway.upstream_key, gateway.gateway_key, PROMPT_TEXT]
    forbidden += fx.REASONING_PIECES + fx.CONTENT_PIECES + [fx.ORDER_URL]
    for text in forbidden:
        assert text not in logs, text
