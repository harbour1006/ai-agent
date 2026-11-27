"""Usage extraction, for observation only in stage 1 (nothing is billed).

The upstream answers in two shapes (UPSTREAM_NOTES, two-shape comparison):
- every SSE chunk carries a *cumulative* usage object, or
- only the final chunk (with ``choices: []``) carries usage.
Both are handled the same way: the final usage is the usage of the most recent chunk that
carried one. Never add usage values across chunks.
"""

import json
import logging
from typing import Any

logger = logging.getLogger("gateway.usage")

# Guard against an upstream that never sends a newline: we only observe, so drop and move on.
_MAX_LINE_BYTES = 1024 * 1024


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _cached_tokens(usage: dict[str, Any]) -> int:
    """Cache-hit input tokens: prompt_cache_hit_tokens, else prompt_tokens_details.cached_tokens,
    else 0 (STAGE-1 T1.8)."""
    hit = _int_or_none(usage.get("prompt_cache_hit_tokens"))
    if hit is not None:
        return hit
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = _int_or_none(details.get("cached_tokens"))
        if cached is not None:
            return cached
    return 0


def normalize_usage(usage: object) -> dict[str, int | None] | None:
    """Flatten the upstream usage object into the fields we log."""
    if not isinstance(usage, dict):
        return None
    completion_details = usage.get("completion_tokens_details")
    return {
        "prompt_tokens": _int_or_none(usage.get("prompt_tokens")),
        "completion_tokens": _int_or_none(usage.get("completion_tokens")),
        "reasoning_tokens": _int_or_none(completion_details.get("reasoning_tokens"))
        if isinstance(completion_details, dict)
        else None,
        "cached_tokens": _cached_tokens(usage),
        "total_tokens": _int_or_none(usage.get("total_tokens")),
    }


def _finish_reason(obj: dict[str, Any]) -> str | None:
    choices = obj.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if isinstance(choice, dict) and choice.get("finish_reason") is not None:
                return str(choice["finish_reason"])
    return None


class CompletionInfo:
    """What we learned about a completion: final usage, reported model, body id, finish reason."""

    def __init__(self) -> None:
        self.usage: dict[str, Any] | None = None
        self.response_model: str | None = None
        self.body_id: str | None = None
        self.finish_reason: str | None = None

    def observe(self, obj: object) -> None:
        if not isinstance(obj, dict):
            return
        usage = obj.get("usage")
        if isinstance(usage, dict):
            # Replace, never accumulate: each chunk's usage is already cumulative.
            self.usage = usage
        model = obj.get("model")
        if isinstance(model, str):
            self.response_model = model
        body_id = obj.get("id")
        if isinstance(body_id, str):
            self.body_id = body_id
        finish_reason = _finish_reason(obj)
        if finish_reason is not None:
            self.finish_reason = finish_reason

    @property
    def normalized_usage(self) -> dict[str, int | None] | None:
        return normalize_usage(self.usage)


def info_from_json_body(body: bytes, request_id: str) -> CompletionInfo:
    info = CompletionInfo()
    try:
        info.observe(json.loads(body))
    except Exception:
        logger.warning(
            "usage_parse_failed", extra={"fields": {"request_id": request_id, "stream": False}}
        )
    return info


class SSEUsageTracker(CompletionInfo):
    """Observes relayed SSE bytes on the side. Must never raise into the relay loop."""

    def __init__(self, request_id: str) -> None:
        super().__init__()
        self._request_id = request_id
        self._buffer = b""
        self._warned = False
        self.done = False  # saw "data: [DONE]"

    def feed(self, data: bytes) -> None:
        try:
            self._buffer += data
            *lines, self._buffer = self._buffer.split(b"\n")
            for line in lines:
                self._handle_line(line)
            if len(self._buffer) > _MAX_LINE_BYTES:
                self._buffer = b""
                self._warn("sse_line_too_long")
        except Exception:
            self._warn("usage_parse_failed")

    def _handle_line(self, line: bytes) -> None:
        line = line.rstrip(b"\r")
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if payload == b"[DONE]":
            self.done = True
            return
        if not payload:
            return
        try:
            obj = json.loads(payload)
        except ValueError:
            self._warn("usage_parse_failed")
            return
        self.observe(obj)

    def _warn(self, event: str) -> None:
        # One warning per stream is enough; parsing problems must not flood logs.
        if not self._warned:
            self._warned = True
            logger.warning(
                event, extra={"fields": {"request_id": self._request_id, "stream": True}}
            )
