"""OpenAI-style errors and upstream error translation (PRD §8, STAGE-1-TASKS.md behaviour 5).

Messages returned to clients are always our own wording; upstream error text never leaves the
gateway except as a redacted field in our own logs.
"""

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from fastapi.responses import JSONResponse

# Log tags required by STAGE-1-TASKS.md.
TAG_UPSTREAM_ACCOUNT_ISSUE = "upstream_account_issue"
TAG_UPSTREAM_QUOTA_EXHAUSTED = "upstream_quota_exhausted"
TAG_UPSTREAM_CONFIG_ERROR = "upstream_config_error"

# Fragments like "(request_id: 96c36d0a-...)" (ASCII or full-width punctuation) are removed from
# every message we return, whatever its origin.
_REQUEST_ID_FRAGMENT_RE = re.compile(r"\s*[(（]\s*request_id\s*[:：][^)）]*[)）]", re.IGNORECASE)


def scrub_message(message: str) -> str:
    return _REQUEST_ID_FRAGMENT_RE.sub("", message).strip()


class GatewayError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        type_: str,
        code: str | None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.type = type_
        self.code = code
        self.headers = headers

    def to_response(self) -> JSONResponse:
        return error_response(self.status_code, self.message, self.type, self.code, self.headers)


def error_body(message: str, type_: str, code: str | None) -> dict:
    return {"error": {"message": scrub_message(message), "type": type_, "code": code}}


def error_response(
    status_code: int,
    message: str,
    type_: str,
    code: str | None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content=error_body(message, type_, code), headers=headers
    )


@dataclass(frozen=True)
class ParsedUpstreamError:
    """Upstream error body as understood by the gateway; used only for logging."""

    format: str  # "openai" | "moma_base_result" | "spring" | "flat" | "unparsed"
    code: str | None
    message: str | None


def _str_or_none(value: object) -> str | None:
    return None if value is None else str(value)


def parse_upstream_error(body: bytes) -> ParsedUpstreamError:
    """Parse the known upstream error formats, falling back to "unparsed".

    A: {"error": {...}}; B: {"state", "errorCode", "errorMessage"}; C (Spring):
    {"timestamp", "status", "error", "message", "path"}; D (flat, measured by E4b):
    {"message", "type", "code": <number>}.
    """
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return ParsedUpstreamError("unparsed", None, None)
    if not isinstance(data, dict):
        return ParsedUpstreamError("unparsed", None, None)

    # Format A: {"error": {"message", "type", "code"}}
    err = data.get("error")
    if isinstance(err, dict):
        return ParsedUpstreamError(
            "openai",
            _str_or_none(err.get("code") or err.get("type")),
            _str_or_none(err.get("message")),
        )
    # Format B: {"state", "errorCode", "errorMessage"}
    if "errorCode" in data or "errorMessage" in data:
        return ParsedUpstreamError(
            "moma_base_result",
            _str_or_none(data.get("errorCode")),
            _str_or_none(data.get("errorMessage")),
        )
    # Format C (Spring): {"timestamp", "status", "error", "message", "path"}
    if "status" in data and ("error" in data or "message" in data):
        return ParsedUpstreamError(
            "spring", _str_or_none(data.get("error")), _str_or_none(data.get("message"))
        )
    # Format D (flat): {"message", "type", "code": <number>}
    code = data.get("code")
    if "message" in data and isinstance(code, int) and not isinstance(code, bool):
        return ParsedUpstreamError("flat", str(code), _str_or_none(data.get("message")))
    return ParsedUpstreamError("unparsed", None, None)


def matches_any(body: bytes, patterns: Sequence[str]) -> bool:
    text = body.decode("utf-8", errors="replace").lower()
    return any(p and p.lower() in text for p in patterns)


@dataclass(frozen=True)
class UpstreamErrorMapping:
    error: GatewayError
    log_level: int
    tag: str | None = None


_GENERIC_UPSTREAM_ERROR = "The upstream service returned an error. Please retry later."


def map_upstream_error(
    upstream_status: int,
    body: bytes,
    quota_patterns: Sequence[str],
    forbidden_quota_patterns: Sequence[str] = (),
) -> UpstreamErrorMapping:
    """Translate a non-2xx upstream response into the error we return to the client."""
    match upstream_status:
        case 400 if parse_upstream_error(body).code == "model_not_found":
            # The model we route to is not served by that endpoint: our configuration is wrong,
            # not the client's request.
            return UpstreamErrorMapping(
                _service_unavailable(), logging.ERROR, TAG_UPSTREAM_CONFIG_ERROR
            )
        case 400:
            return UpstreamErrorMapping(
                GatewayError(
                    400,
                    "The request was rejected as invalid. Please check the request parameters.",
                    "invalid_request_error",
                    "invalid_request",
                ),
                logging.INFO,
            )
        case 404:
            return UpstreamErrorMapping(
                GatewayError(
                    404,
                    "The requested model or resource does not exist.",
                    "invalid_request_error",
                    "not_found",
                ),
                logging.INFO,
            )
        case 405:
            return UpstreamErrorMapping(
                GatewayError(
                    405, "Method not allowed.", "invalid_request_error", "method_not_allowed"
                ),
                logging.INFO,
            )
        case 403 if matches_any(body, forbidden_quota_patterns):
            # Free quota used up / not subscribed: our upstream balance or subscription.
            return UpstreamErrorMapping(
                _service_unavailable(), logging.ERROR, TAG_UPSTREAM_QUOTA_EXHAUSTED
            )
        case 401 | 403:
            # Our own upstream account is broken (key, balance, subscription): not the client's
            # fault. Never return any upstream text (it may contain ordering URLs).
            return UpstreamErrorMapping(
                _service_unavailable(), logging.ERROR, TAG_UPSTREAM_ACCOUNT_ISSUE
            )
        case 429 if matches_any(body, quota_patterns):
            return UpstreamErrorMapping(
                _service_unavailable(), logging.ERROR, TAG_UPSTREAM_QUOTA_EXHAUSTED
            )
        case 429:
            return UpstreamErrorMapping(
                GatewayError(
                    429,
                    "The upstream model service is rate limited. Please retry later.",
                    "rate_limit_error",
                    "upstream_rate_limited",
                ),
                logging.WARNING,
            )
        case 502 | 503 | 504:
            return UpstreamErrorMapping(
                GatewayError(
                    upstream_status, _GENERIC_UPSTREAM_ERROR, "api_error", "upstream_error"
                ),
                logging.WARNING,
            )
        case _ if 400 <= upstream_status < 500:
            # Not documented upstream; keep the status, use generic wording.
            return UpstreamErrorMapping(
                GatewayError(
                    upstream_status,
                    "The request could not be processed.",
                    "invalid_request_error",
                    "invalid_request",
                ),
                logging.WARNING,
            )
        case _:
            # 500 and anything else unexpected (including 1xx/3xx): bad gateway.
            return UpstreamErrorMapping(
                GatewayError(502, _GENERIC_UPSTREAM_ERROR, "api_error", "upstream_error"),
                logging.WARNING,
            )


def _service_unavailable() -> GatewayError:
    return GatewayError(
        503,
        "The model service is temporarily unavailable. Please retry later.",
        "api_error",
        "service_unavailable",
    )


def upstream_connection_error() -> GatewayError:
    return GatewayError(
        502, "Failed to connect to the upstream model service.", "api_error", "upstream_unreachable"
    )


def upstream_timeout_error() -> GatewayError:
    return GatewayError(
        504, "The upstream model service timed out.", "api_error", "upstream_timeout"
    )


# --- Gateway-side admission errors (STAGE-2-TASKS.md T2.4 to T2.6) ----------------------------


def model_not_allowed(model: str) -> GatewayError:
    return GatewayError(
        403,
        f"This API key is not allowed to use the model `{model[:200]}`.",
        "invalid_request_error",
        "model_not_allowed",
    )


def rate_limit_exceeded(retry_after: int) -> GatewayError:
    return GatewayError(
        429,
        "Request rate limit exceeded: this API key has reached its requests-per-minute limit. "
        f"Please retry after {retry_after} seconds.",
        "rate_limit_error",
        "rate_limit_exceeded",
        {"Retry-After": str(retry_after)},
    )


def concurrency_limit_exceeded() -> GatewayError:
    return GatewayError(
        429,
        "Concurrency limit exceeded: this API key already has the maximum number of requests "
        "in progress.",
        "rate_limit_error",
        "concurrency_limit_exceeded",
        {"Retry-After": "1"},
    )


def server_busy(retry_after: int) -> GatewayError:
    return GatewayError(
        429,
        "The service is busy and the request could not be scheduled in time. Please retry later.",
        "rate_limit_error",
        "server_busy",
        {"Retry-After": str(retry_after)},
    )


def insufficient_quota() -> GatewayError:
    """The customer's own balance cannot cover the request (PRD §8: 402)."""
    return GatewayError(
        402,
        "Insufficient balance: your account balance cannot cover this request "
        "(including its max_tokens). Please top up and retry.",
        "insufficient_quota",
        "insufficient_quota",
    )
