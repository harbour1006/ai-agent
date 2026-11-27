"""Upstream error parsing and mapping (unit level)."""

import logging

import pytest

from app.config import DEFAULT_FORBIDDEN_QUOTA_PATTERNS, DEFAULT_QUOTA_EXHAUSTED_PATTERNS
from app.core.errors import (
    TAG_UPSTREAM_ACCOUNT_ISSUE,
    TAG_UPSTREAM_CONFIG_ERROR,
    TAG_UPSTREAM_QUOTA_EXHAUSTED,
    error_response,
    map_upstream_error,
    parse_upstream_error,
    scrub_message,
)
from app.core.logging import redact_text
from tests.fixtures import upstream as fx

TAG_QUOTA = TAG_UPSTREAM_QUOTA_EXHAUSTED
TAG_CONFIG = TAG_UPSTREAM_CONFIG_ERROR


@pytest.mark.parametrize(
    ("scenario", "fmt", "code"),
    [
        ("err_400_moma", "moma_base_result", "BAD_REQUEST"),
        ("err_401_openai", "openai", "invalid_authentication_error"),  # no code: type is used
        ("err_403_openai", "openai", "invalid_authentication_error"),
        ("err_404_openai", "openai", "not_found_error"),
        ("err_405_moma", "moma_base_result", "Method Not Allowed"),
        ("err_429_spring", "spring", "Too Many Requests"),
        ("err_429_quota", "spring", "Quota Exceeded"),
        ("err_502_moma", "moma_base_result", "BAD_GATEWAY"),
        ("err_502_html", "unparsed", None),
        ("err_400_garbage", "unparsed", None),
        # Real E4b bodies.
        ("err_401_real", "openai", "401"),
        ("err_400_model_not_found", "openai", "model_not_found"),
        ("err_400_flat", "flat", "400"),
        ("err_400_request_id", "openai", "invalid_request_error"),
    ],
)
def test_parse_three_formats_and_fallback(scenario: str, fmt: str, code: str | None) -> None:
    _, body = fx.error_body(scenario)
    parsed = parse_upstream_error(body)
    assert parsed.format == fmt
    assert parsed.code == code


@pytest.mark.parametrize(
    "body", [b"", b"null", b"[]", b'"x"', b"{}", b'{"error": "flat"}', b"\xff"]
)
def test_parse_never_raises(body: bytes) -> None:
    assert parse_upstream_error(body).format == "unparsed"


@pytest.mark.parametrize(
    ("status", "body", "expected_status", "type_", "level", "tag"),
    [
        (400, b"{}", 400, "invalid_request_error", logging.INFO, None),
        (404, b"{}", 404, "invalid_request_error", logging.INFO, None),
        (405, b"{}", 405, "invalid_request_error", logging.INFO, None),
        (401, b"{}", 503, "api_error", logging.ERROR, TAG_UPSTREAM_ACCOUNT_ISSUE),
        (403, b"{}", 503, "api_error", logging.ERROR, TAG_UPSTREAM_ACCOUNT_ISSUE),
        (403, "免费额度已用完".encode(), 503, "api_error", logging.ERROR, TAG_QUOTA),
        (403, "暂未订购该模型".encode(), 503, "api_error", logging.ERROR, TAG_QUOTA),
        (400, b'{"error":{"code":"model_not_found"}}', 503, "api_error", logging.ERROR, TAG_CONFIG),
        (
            404,
            b'{"error":{"code":"model_not_found"}}',
            404,
            "invalid_request_error",
            logging.INFO,
            None,
        ),
        (429, b'{"error":"Too Many Requests"}', 429, "rate_limit_error", logging.WARNING, None),
        (
            429,
            b'{"error":"quota exceeded"}',
            503,
            "api_error",
            logging.ERROR,
            TAG_UPSTREAM_QUOTA_EXHAUSTED,
        ),
        (502, b"", 502, "api_error", logging.WARNING, None),
        (503, b"", 503, "api_error", logging.WARNING, None),
        (504, b"", 504, "api_error", logging.WARNING, None),
        (500, b"", 502, "api_error", logging.WARNING, None),
        (302, b"", 502, "api_error", logging.WARNING, None),
        (422, b"", 422, "invalid_request_error", logging.WARNING, None),
    ],
)
def test_mapping_table(
    status: int, body: bytes, expected_status: int, type_: str, level: int, tag: str | None
) -> None:
    mapping = map_upstream_error(
        status, body, DEFAULT_QUOTA_EXHAUSTED_PATTERNS, DEFAULT_FORBIDDEN_QUOTA_PATTERNS
    )
    assert mapping.error.status_code == expected_status
    assert mapping.error.type == type_
    assert mapping.log_level == level
    assert mapping.tag == tag


def test_quota_patterns_are_configurable() -> None:
    body = b'{"state":"Error","errorCode":"BALANCE_EMPTY","errorMessage":"x"}'
    assert map_upstream_error(429, body, DEFAULT_QUOTA_EXHAUSTED_PATTERNS).error.status_code == 429
    assert map_upstream_error(429, body, ["BALANCE_EMPTY"]).error.status_code == 503
    assert map_upstream_error(429, body, [""]).error.status_code == 429


def test_mapped_messages_never_contain_upstream_text() -> None:
    for scenario in fx.ERROR_SCENARIOS:
        status, body = fx.error_body(scenario)
        message = map_upstream_error(
            status, body, DEFAULT_QUOTA_EXHAUSTED_PATTERNS, DEFAULT_FORBIDDEN_QUOTA_PATTERNS
        ).error.message
        assert "订购" not in message
        assert "http" not in message
        assert body.decode(errors="replace") not in message


def test_redact_text() -> None:
    text = (
        "Authorization: Bearer abc.def-123 key sk-ABCDEFGH12345678 "
        "订购地址 https://order.example.invalid/x?y=1 开通"
    )
    redacted = redact_text(text, 1000)
    assert "abc.def-123" not in redacted
    assert "sk-ABCDEFGH12345678" not in redacted
    assert "order.example.invalid" not in redacted
    assert "<URL>" in redacted
    assert redact_text("x" * 50, 10) == "x" * 10 + "...<truncated>"


def test_forbidden_patterns_are_configurable() -> None:
    body = b'{"error":{"message":"balance empty"}}'
    assert map_upstream_error(403, body, [], []).tag == TAG_UPSTREAM_ACCOUNT_ISSUE
    assert map_upstream_error(403, body, [], ["balance"]).tag == TAG_UPSTREAM_QUOTA_EXHAUSTED


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Invalid value (request_id: 96c36d0a-599b-9357) please fix", "Invalid value please fix"),
        ("Bad (request_id:abc)", "Bad"),
        ("坏请求（request_id：abc-123）", "坏请求"),
        ("Bad (REQUEST_ID: x)", "Bad"),
        ("No id here (see docs)", "No id here (see docs)"),
    ],
)
def test_scrub_request_id_fragments(message: str, expected: str) -> None:
    assert scrub_message(message) == expected


def test_error_response_always_scrubs() -> None:
    response = error_response(400, "x (request_id: abc)", "invalid_request_error", None)
    assert b"request_id" not in response.body
