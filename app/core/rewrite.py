"""Response rewriting (STAGE-3-TASKS.md T3.5), non-stream bodies and every stream chunk.

- ``id`` becomes the gateway's ``chatcmpl-<request id>``; ``model`` becomes the model name the
  client requested.
- ``u_trace_id``, ``sla_metrics`` and ``system_fingerprint`` are removed.
- Everything else is kept, in the same order. Streams stay event-by-event: only the unfinished
  tail of the current event is held between network chunks.
- Anything that cannot be parsed is never passed through: the caller treats it as an upstream
  error. Upstream error objects inside a stream are treated the same way (they may contain
  upstream text).
The original ``id`` / ``model`` are observed before rewriting, for logs and records.
"""

import json
from collections.abc import Callable
from typing import Any

REMOVED_FIELDS = ("u_trace_id", "sla_metrics", "system_fingerprint")

_MAX_PENDING_BYTES = 1024 * 1024


class RewriteError(Exception):
    """The upstream sent something the gateway cannot safely relay."""


def gateway_completion_id(request_id: str) -> str:
    return f"chatcmpl-{request_id.removeprefix('req_')}"


def rewrite_object(obj: dict[str, Any], completion_id: str, model: str) -> dict[str, Any]:
    """A rewritten copy; ``obj`` itself (as seen by observers) is left untouched."""
    if "error" in obj:
        raise RewriteError("upstream error object")
    out = {k: v for k, v in obj.items() if k not in REMOVED_FIELDS}
    out["id"] = completion_id
    out["model"] = model
    return out


def dumps(obj: Any) -> bytes:
    # Compact, non-ASCII kept: the same serialisation style as the upstream.
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def rewrite_body(
    body: bytes, completion_id: str, model: str, observe: Callable[[dict[str, Any]], None]
) -> bytes:
    """Rewrite a non-stream JSON body. ``observe`` sees the original object first."""
    try:
        obj = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise RewriteError("invalid JSON body") from exc
    if not isinstance(obj, dict):
        raise RewriteError("JSON body is not an object")
    observe(obj)
    return dumps(rewrite_object(obj, completion_id, model))


class SSERewriter:
    """Incremental SSE rewriter. ``feed``/``finish`` return bytes ready to send (whole events)."""

    def __init__(
        self, completion_id: str, model: str, observe: Callable[[dict[str, Any]], None]
    ) -> None:
        self._completion_id = completion_id
        self._model = model
        self._observe = observe
        self._pending = b""  # unfinished line
        self._event: list[bytes] = []  # lines of the current, unfinished event
        self.done = False  # saw data: [DONE]

    def feed(self, data: bytes) -> bytes:
        self._pending += data
        *lines, self._pending = self._pending.split(b"\n")
        if len(self._pending) > _MAX_PENDING_BYTES:
            raise RewriteError("SSE line too long")
        out = []
        for line in lines:
            line = line.removesuffix(b"\r")
            if line:
                self._event.append(line)
            elif self._event:
                out.append(self._emit())
        return b"".join(out)

    def finish(self) -> bytes:
        """End of upstream: flush a last event the upstream did not terminate."""
        if self._pending.strip():
            self._event.append(self._pending.removesuffix(b"\r"))
        self._pending = b""
        return self._emit() if self._event else b""

    def _emit(self) -> bytes:
        lines, self._event = self._event, []
        comments = [line for line in lines if line.startswith(b":")]
        data = []
        for line in lines:
            if line.startswith(b":"):
                continue
            if not line.startswith(b"data:"):
                raise RewriteError("unexpected SSE field")
            value = line[5:]
            data.append(value[1:] if value.startswith(b" ") else value)
        out = list(comments)
        if data:
            payload = b"\n".join(data)
            if payload.strip() == b"[DONE]":
                self.done = True
                out.append(b"data: [DONE]")
            else:
                try:
                    obj = json.loads(payload)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise RewriteError("invalid JSON chunk") from exc
                if not isinstance(obj, dict):
                    raise RewriteError("chunk is not an object")
                self._observe(obj)
                out.append(b"data: " + dumps(rewrite_object(obj, self._completion_id, self._model)))
        return b"\n".join(out) + b"\n\n"
