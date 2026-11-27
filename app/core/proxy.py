"""Transparent relay of POST /v1/chat/completions to the upstream (STAGE-1-TASKS.md T1.3).

- The request body is forwarded byte-for-byte; it is parsed only to read ``model`` and ``stream``.
- Successful responses are relayed unchanged; streams are relayed chunk by chunk, never buffered.
- Only our own response headers are returned (upstream headers are never copied).
- If the client disconnects, the upstream request is cancelled.
"""

import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app.config import Settings
from app.core.errors import (
    GatewayError,
    error_response,
    map_upstream_error,
    parse_upstream_error,
    upstream_connection_error,
    upstream_timeout_error,
)
from app.core.logging import AccessLog, redact_text
from app.core.usage import CompletionInfo, SSEUsageTracker, info_from_json_body
from app.upstream.base import ModelRouter
from app.upstream.moma import build_upstream_headers, upstream_request_ids

# Logged as status when the client went away before we could answer (nginx convention).
CLIENT_CLOSED_REQUEST = 499


@dataclass
class ProxyContext:
    settings: Settings
    client: httpx.AsyncClient
    router: ModelRouter


def _ms_since(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


async def _wait_for_disconnect(receive: Receive) -> None:
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return


async def _run_until_disconnect[T](
    receive: Receive, fn: Callable[[], Awaitable[T]]
) -> tuple[T | None, bool]:
    """Run ``fn``; if the client disconnects first, cancel it.

    Returns ``(result, disconnected)``. Exceptions raised by ``fn`` propagate unchanged.
    """
    result: T | None = None
    error: Exception | None = None
    disconnected = False

    async with anyio.create_task_group() as tg:

        async def run() -> None:
            nonlocal result, error
            try:
                result = await fn()
            except Exception as exc:
                error = exc
            finally:
                tg.cancel_scope.cancel()

        async def watch() -> None:
            nonlocal disconnected
            await _wait_for_disconnect(receive)
            disconnected = True
            tg.cancel_scope.cancel()

        tg.start_soon(run)
        tg.start_soon(watch)

    if error is not None and not disconnected:
        raise error
    return result, disconnected


async def handle_chat_completions(request: Request, ctx: ProxyContext) -> Response:
    start = time.monotonic()
    log = AccessLog(request_id=request.state.request_id)
    try:
        return await _handle(request, ctx, log, start)
    except Exception:
        log.status = 500
        log.outcome = "gateway_error"
        log.error = "internal_error"
        log.latency_ms = _ms_since(start)
        log.emit(logging.ERROR, exc_info=True)
        return error_response(500, "Internal server error.", "api_error", "internal_error")


async def _handle(request: Request, ctx: ProxyContext, log: AccessLog, start: float) -> Response:
    body = await request.body()
    try:
        payload = json.loads(body)
    except ValueError:
        return _reject(
            log,
            start,
            GatewayError(
                400, "The request body must be valid JSON.", "invalid_request_error", "invalid_json"
            ),
        )
    model = payload.get("model") if isinstance(payload, dict) else None
    if not isinstance(model, str) or not model:
        return _reject(
            log,
            start,
            GatewayError(
                400,
                "You must provide a model parameter.",
                "invalid_request_error",
                "missing_model",
            ),
        )
    stream = payload.get("stream") is True
    log.requested_model = model
    log.stream = stream

    route = ctx.router.resolve(model)
    if route is None:
        return _reject(
            log,
            start,
            GatewayError(
                404,
                f"The model `{model[:200]}` does not exist or is not available.",
                "invalid_request_error",
                "model_not_found",
            ),
        )

    log.upstream_model = model
    if route.upstream_model.lower() != model.lower():
        # Public id differs from the upstream name: the only case where the body is rewritten.
        payload["model"] = route.upstream_model
        body = json.dumps(payload, ensure_ascii=False).encode()
        log.upstream_model = route.upstream_model
    url = route.upstream_url

    headers = build_upstream_headers(ctx.settings.upstream_api_key, request.headers)
    if stream:
        return await _stream(request, ctx, log, start, url, body, headers)
    return await _non_stream(request, ctx, log, start, url, body, headers)


async def _non_stream(
    request: Request,
    ctx: ProxyContext,
    log: AccessLog,
    start: float,
    url: str,
    body: bytes,
    headers: dict[str, str],
) -> Response:
    settings = ctx.settings
    timeout = httpx.Timeout(settings.non_stream_timeout, connect=settings.connect_timeout)
    upstream_request = ctx.client.build_request(
        "POST", url, content=body, headers=headers, timeout=timeout
    )

    async def call() -> tuple[httpx.Response, bytes]:
        with anyio.fail_after(settings.non_stream_timeout):
            response = await ctx.client.send(upstream_request, stream=True)
            try:
                log.ttfb_ms = _ms_since(start)
                content = await response.aread()
            finally:
                await response.aclose()
        return response, content

    try:
        result, disconnected = await _run_until_disconnect(request.receive, call)
    except (httpx.TimeoutException, TimeoutError):
        return _transport_failure(log, start, upstream_timeout_error())
    except httpx.HTTPError:
        return _transport_failure(log, start, upstream_connection_error())

    if disconnected or result is None:
        return _client_disconnected(log, start)

    response, content = result
    log.upstream_status = response.status_code
    log.upstream_request_id, log.upstream_header_request_id = upstream_request_ids(response.headers)
    if not response.is_success:
        return _upstream_error(ctx, log, start, response.status_code, content)

    _apply_info(log, info_from_json_body(content, log.request_id))
    log.status = response.status_code
    log.outcome = "completed"
    log.latency_ms = _ms_since(start)
    log.emit()
    # Content-Type goes in as a header, not media_type, so Starlette does not rewrite it.
    content_type = response.headers.get("content-type")
    return Response(
        content=content,
        status_code=response.status_code,
        headers={"Content-Type": content_type} if content_type else None,
    )


async def _stream(
    request: Request,
    ctx: ProxyContext,
    log: AccessLog,
    start: float,
    url: str,
    body: bytes,
    headers: dict[str, str],
) -> Response:
    settings = ctx.settings
    # No total timeout for streams; the read timeout bounds the idle time between two chunks.
    timeout = httpx.Timeout(settings.stream_idle_timeout, connect=settings.connect_timeout)
    upstream_request = ctx.client.build_request(
        "POST", url, content=body, headers=headers, timeout=timeout
    )

    async def open_stream() -> tuple[httpx.Response, bytes | None]:
        response = await ctx.client.send(upstream_request, stream=True)
        if response.is_success:
            return response, None
        # Error before any output: read the (small) error body so we can still pick the status.
        try:
            return response, await response.aread()
        finally:
            await response.aclose()

    try:
        result, disconnected = await _run_until_disconnect(request.receive, open_stream)
    except httpx.TimeoutException:
        return _transport_failure(log, start, upstream_timeout_error())
    except httpx.HTTPError:
        return _transport_failure(log, start, upstream_connection_error())

    if disconnected or result is None:
        if result is not None:
            with anyio.CancelScope(shield=True):
                await result[0].aclose()
        return _client_disconnected(log, start)

    response, error_body = result
    log.upstream_status = response.status_code
    log.upstream_request_id, log.upstream_header_request_id = upstream_request_ids(response.headers)
    if error_body is not None:
        return _upstream_error(ctx, log, start, response.status_code, error_body)

    log.status = response.status_code
    return _RelayResponse(_StreamRelay(response, log, start))


class _StreamRelay:
    """Relays upstream SSE bytes and observes usage on the side."""

    def __init__(self, upstream: httpx.Response, log: AccessLog, start: float) -> None:
        self.upstream = upstream
        self.log = log
        self.start = start
        self.tracker = SSEUsageTracker(log.request_id)
        self.outcome: str | None = None  # stays None if the client went away mid-stream
        self._finalized = False

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self.upstream.aiter_bytes():
                if self.log.ttfb_ms is None:
                    self.log.ttfb_ms = _ms_since(self.start)
                self.tracker.feed(chunk)
                yield chunk
        except httpx.TimeoutException:
            # Status line already sent: we can only end the stream and log.
            self.outcome = "upstream_idle_timeout"
        except httpx.HTTPError:
            self.outcome = "upstream_stream_error"
        else:
            self.outcome = "completed" if self.tracker.done else "upstream_stream_incomplete"

    async def finalize(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        try:
            # Closing the upstream response cancels the upstream request if it is still running.
            await self.upstream.aclose()
        finally:
            log = self.log
            _apply_info(log, self.tracker)
            log.outcome = self.outcome or "client_disconnected"
            log.latency_ms = _ms_since(self.start)
            if log.outcome == "completed":
                log.emit()
            else:
                log.error = log.outcome
                log.emit(logging.WARNING)


class _RelayResponse(StreamingResponse):
    def __init__(self, relay: _StreamRelay) -> None:
        super().__init__(
            relay.iter_bytes(),
            status_code=relay.upstream.status_code,
            # Content-Type as a header so Starlette does not append "; charset=utf-8".
            headers={
                "Content-Type": relay.upstream.headers.get("content-type") or "text/event-stream",
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )
        self._relay = relay

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Watch for client disconnects ourselves instead of relying on Starlette's
        # ASGI-spec-version-dependent behaviour: we must cancel the upstream either way.
        try:
            async with anyio.create_task_group() as tg:

                async def watch() -> None:
                    await _wait_for_disconnect(receive)
                    tg.cancel_scope.cancel()

                tg.start_soon(watch)
                try:
                    await self.stream_response(send)
                finally:
                    tg.cancel_scope.cancel()
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
                await self._relay.finalize()


def _apply_info(log: AccessLog, info: CompletionInfo) -> None:
    log.usage = info.normalized_usage
    log.upstream_model_reported = info.response_model
    log.response_model = info.response_model
    log.upstream_body_id = info.body_id
    log.finish_reason = info.finish_reason


def _reject(log: AccessLog, start: float, error: GatewayError) -> Response:
    log.status = error.status_code
    log.outcome = "gateway_error"
    log.error = error.code
    log.latency_ms = _ms_since(start)
    log.emit()
    return error.to_response()


def _transport_failure(log: AccessLog, start: float, error: GatewayError) -> Response:
    log.status = error.status_code
    log.outcome = "upstream_error"
    log.error = error.code
    log.latency_ms = _ms_since(start)
    log.emit(logging.WARNING)
    return error.to_response()


def _client_disconnected(log: AccessLog, start: float) -> Response:
    log.status = CLIENT_CLOSED_REQUEST
    log.outcome = "client_disconnected"
    log.error = "client_disconnected"
    log.latency_ms = _ms_since(start)
    log.emit(logging.WARNING)
    # Never delivered: the client is gone.
    return Response(status_code=CLIENT_CLOSED_REQUEST)


def _upstream_error(
    ctx: ProxyContext, log: AccessLog, start: float, upstream_status: int, body: bytes
) -> Response:
    settings = ctx.settings
    mapping = map_upstream_error(
        upstream_status,
        body,
        settings.quota_exhausted_patterns,
        settings.forbidden_quota_patterns,
    )
    parsed = parse_upstream_error(body)
    max_chars = settings.log_upstream_error_body_max_chars
    log.status = mapping.error.status_code
    log.outcome = "upstream_error"
    log.error = mapping.error.code
    log.tag = mapping.tag
    log.upstream_error_format = parsed.format
    log.upstream_error_code = redact_text(parsed.code, 200) if parsed.code else None
    log.upstream_error_body = redact_text(body.decode("utf-8", errors="replace"), max_chars)
    log.latency_ms = _ms_since(start)
    log.emit(mapping.log_level)
    return mapping.error.to_response()
