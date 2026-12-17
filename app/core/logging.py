"""Structured JSON logging and redaction.

Rules (AGENTS.md): never log keys, prompts or model output; redact sensitive values.
Callers pass structured data via ``extra={"fields": {...}}``.
"""

import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

_BEARER_RE = re.compile(r"(?i)bearer\s+[^\s\"',}]+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")
_URL_RE = re.compile(r"(?i)\bhttps?://[^\s\"'<>，。；）)]+")


def redact_text(text: str, max_chars: int) -> str:
    """Redact credentials and URLs (e.g. upstream ordering links) and truncate."""
    text = _BEARER_RE.sub("Bearer <REDACTED>", text)
    text = _SK_RE.sub("<REDACTED>", text)
    text = _URL_RE.sub("<URL>", text)
    if len(text) > max_chars:
        text = text[:max_chars] + "...<truncated>"
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            data.update(fields)
        if record.exc_info:
            # Exception type only: messages/tracebacks may carry request content.
            data["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    logger = logging.getLogger("gateway")
    logger.setLevel(level)
    if not any(isinstance(h.formatter, JsonFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    # httpx logs every request URL at INFO; keep the access log as the single source.
    logging.getLogger("httpx").setLevel(logging.WARNING)


access_logger = logging.getLogger("gateway.access")


@dataclass
class AccessLog:
    """One structured line per chat/completions request (STAGE-1-TASKS.md behaviour 8)."""

    request_id: str
    stream: bool = False
    customer_id: str | None = None
    key_id: str | None = None
    requested_model: str | None = None  # "model" sent by the client (public id)
    upstream_model: str | None = None  # model name we sent upstream (config upstream_model)
    upstream_model_reported: str | None = None  # "model" in the upstream response
    response_model: str | None = None  # same as upstream_model_reported (STAGE-1 behaviour 8)
    # x-modelverse-request-id, else x-request-id (the new response shape lacks the former).
    upstream_request_id: str | None = None
    upstream_header_request_id: str | None = None  # raw upstream x-request-id header
    upstream_body_id: str | None = None  # "id" in the upstream response body / chunks
    status: int | None = None
    upstream_status: int | None = None
    latency_ms: int | None = None
    ttfb_ms: int | None = None
    queue_wait_ms: int | None = None
    gate_outcome: str | None = None  # "passed" | "queued" | "timeout"; None if never reached
    # Stage 4 (micro-yuan): amount held before forwarding, amount charged at settlement, the
    # balance after settlement, and the available balance when a request is refused with 402.
    hold_micro: int | None = None
    charged_micro: int | None = None
    balance_after_micro: int | None = None
    available_micro: int | None = None
    finish_reason: str | None = None
    usage: dict[str, int | None] | None = None
    # "completed" | "client_disconnected" | "upstream_stream_error" | "upstream_idle_timeout"
    # | "upstream_error" | "gateway_error"
    outcome: str | None = None
    error: str | None = None
    tag: str | None = None
    upstream_error_format: str | None = None
    upstream_error_code: str | None = None
    # Redacted upstream error body. The only place upstream error text may appear.
    upstream_error_body: str | None = None

    def __post_init__(self) -> None:
        self._deferred = False
        self._pending: tuple[int, bool] | None = None

    def defer(self) -> None:
        """Hold back emit() until flush(): the line is written after settlement, so it can
        carry the charged amount and the balance."""
        self._deferred = True

    def emit(self, level: int = logging.INFO, exc_info: bool = False) -> None:
        if self._deferred:
            self._pending = (level, exc_info)
            return
        access_logger.log(
            level, "chat_completion", exc_info=exc_info, extra={"fields": asdict(self)}
        )

    def flush(self) -> None:
        self._deferred = False
        pending, self._pending = self._pending, None
        if pending is not None:
            self.emit(*pending)
