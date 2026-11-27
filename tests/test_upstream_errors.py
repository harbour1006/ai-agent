"""Upstream errors -> OpenAI-style errors, end to end (STAGE-1-TASKS.md behaviour 5)."""

import pytest

from app.core.errors import parse_upstream_error
from tests.conftest import AccessLogs, FakeUpstream, Gateway, chat_body
from tests.fixtures import upstream as fx
from tests.test_proxy import assert_no_upstream_headers, assert_openai_error

# scenario -> (client status, error type, log level, log tag, parsed upstream format)
CASES = {
    "err_400_moma": (400, "invalid_request_error", "INFO", None, "moma_base_result"),
    "err_400_garbage": (400, "invalid_request_error", "INFO", None, "unparsed"),
    "err_404_openai": (404, "invalid_request_error", "INFO", None, "openai"),
    "err_405_moma": (405, "invalid_request_error", "INFO", None, "moma_base_result"),
    "err_401_openai": (503, "api_error", "ERROR", "upstream_account_issue", "openai"),
    "err_401_real": (503, "api_error", "ERROR", "upstream_account_issue", "openai"),
    "err_403_forbidden": (503, "api_error", "ERROR", "upstream_account_issue", "openai"),
    "err_403_openai": (503, "api_error", "ERROR", "upstream_quota_exhausted", "openai"),
    "err_400_model_not_found": (503, "api_error", "ERROR", "upstream_config_error", "openai"),
    "err_400_flat": (400, "invalid_request_error", "INFO", None, "flat"),
    "err_400_request_id": (400, "invalid_request_error", "INFO", None, "openai"),
    "err_429_spring": (429, "rate_limit_error", "WARNING", None, "spring"),
    "err_429_quota": (503, "api_error", "ERROR", "upstream_quota_exhausted", "spring"),
    "err_500_text": (502, "api_error", "WARNING", None, "unparsed"),
    "err_502_moma": (502, "api_error", "WARNING", None, "moma_base_result"),
    "err_502_html": (502, "api_error", "WARNING", None, "unparsed"),
    "err_503_moma": (503, "api_error", "WARNING", None, "moma_base_result"),
    "err_504_moma": (504, "api_error", "WARNING", None, "moma_base_result"),
}


def _upstream_texts(scenario: str) -> list[str]:
    """Distinctive upstream strings that must never reach the client."""
    _, body = fx.error_body(scenario)
    parsed = parse_upstream_error(body)
    texts = [body.decode(), fx.ORDER_URL, "订购", "order.example.invalid"]
    # Standard OpenAI error types are our own vocabulary too, not leaked upstream text.
    own_vocabulary = {"invalid_request_error", "rate_limit_error", "api_error"}
    return texts + [t for t in (parsed.message, parsed.code) if t and t not in own_vocabulary]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("scenario", sorted(CASES))
def test_upstream_error_translated(
    scenario: str, stream: bool, gateway: Gateway, access_logs: AccessLogs
) -> None:
    status, type_, level, tag, fmt = CASES[scenario]
    with gateway.client() as client:
        response = client.post(
            "/v1/chat/completions", json=chat_body(model=f"fake-{scenario}", stream=stream)
        )
    error = assert_openai_error(response, status)
    assert error["type"] == type_
    assert_no_upstream_headers(response)
    for text in _upstream_texts(scenario):
        assert text not in response.text, text
    assert "request_id" not in error["message"]

    record, log = access_logs.wait(response.headers["x-request-id"])
    assert record.levelname == level
    assert log["tag"] == tag
    assert log["status"] == status
    assert log["upstream_status"] == fx.error_body(scenario)[0]
    assert log["upstream_error_format"] == fmt
    assert log["upstream_request_id"] == fx.UPSTREAM_REQUEST_ID
    assert log["upstream_error_body"]  # recorded, redacted, in its dedicated field only
    assert fx.ORDER_URL not in log["upstream_error_body"]


def test_403_order_text_only_in_dedicated_log_field(
    gateway: Gateway, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model="fake-err_403_openai"))
    assert response.status_code == 503
    assert "订购" not in response.text
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert "订购" in log["upstream_error_body"]
    assert "<URL>" in log["upstream_error_body"]
    others = {k: v for k, v in log.items() if k != "upstream_error_body"}
    assert "订购" not in str(others)
    assert "order.example.invalid" not in access_logs.all_text()


def test_quota_pattern_from_config(gateway_factory, access_logs: AccessLogs) -> None:
    gateway = gateway_factory(quota_exhausted_patterns=["请求超限"])
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model="fake-err_429_spring"))
    assert response.status_code == 503
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["tag"] == "upstream_quota_exhausted"


@pytest.mark.parametrize("stream", [False, True])
def test_upstream_unreachable_is_502(
    stream: bool, gateway: Gateway, access_logs: AccessLogs
) -> None:
    with gateway.client() as client:
        response = client.post(
            "/v1/chat/completions", json=chat_body(model="fake-unreachable", stream=stream)
        )
    assert assert_openai_error(response, 502)["code"] == "upstream_unreachable"
    record, log = access_logs.wait(response.headers["x-request-id"])
    assert record.levelname == "WARNING"


def test_nonstream_total_timeout_is_504(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    gateway = gateway_factory(non_stream_timeout=0.3)
    fake_upstream.state.slow_seconds = 3.0
    with gateway.client() as client:
        response = client.post("/v1/chat/completions", json=chat_body(model="fake-slow_response"))
    assert assert_openai_error(response, 504)["code"] == "upstream_timeout"
    record, log = access_logs.wait(response.headers["x-request-id"])
    assert record.levelname == "WARNING"
    assert log["outcome"] == "upstream_error"
