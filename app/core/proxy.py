"""Relay of POST /v1/chat/completions to the upstream (STAGE-1 T1.3, STAGE-2, STAGE-3).

Admission, in order: API key -> model route -> whitelist -> shared and key RPM/concurrency ->
balance hold (402) -> upstream concurrency gate (fair queue). Whatever is acquired is released
on every path, and every request that got a hold leaves exactly one usage record and is settled
against its hold (app/core/metering.py, app/core/billing.py).

- The request body is forwarded byte-for-byte; it is parsed only to read ``model`` and ``stream``.
- Successful responses are rewritten (app/core/rewrite.py: gateway id, requested model, upstream
  fields removed); streams are rewritten event by event, never buffered.
- Only our own response headers are returned (upstream headers are never copied).
- If the client disconnects, the upstream request is cancelled.
"""

import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace

import anyio
import httpx
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app.config import ModelConfig, Settings
from app.core import catalog, directory, metering
from app.core.alerts import ALERT_TAGS, Alerter
from app.core.auth import Authenticator, invalid_api_key
from app.core.billing import Settler, hold_amount_micro, prepare_request
from app.core.errors import (
    GatewayError,
    concurrency_limit_exceeded,
    error_body,
    error_response,
    insufficient_quota,
    map_upstream_error,
    model_not_allowed,
    parse_upstream_error,
    rate_limit_exceeded,
    server_busy,
    upstream_connection_error,
    upstream_timeout_error,
)
from app.core.estimate import add_choice_chars, count_request_chars
from app.core.gate import (
    Admission,
    ConcurrencyGate,
    GateSlot,
    GateTimeout,
    KeyConcurrencyLimiter,
)
from app.core.logging import AccessLog, redact_text
from app.core.metering import Meter
from app.core.ratelimit import RateLimiter
from app.core.rewrite import RewriteError, SSERewriter, gateway_completion_id, rewrite_body
from app.core.usage import CompletionInfo
from app.db.repo import Principal, Repository
from app.upstream.base import ModelRouter
from app.upstream.moma import build_upstream_headers, upstream_request_ids

# Logged as status when the client went away before we could answer (nginx convention).
CLIENT_CLOSED_REQUEST = 499


@dataclass
class ProxyContext:
    settings: Settings
    client: httpx.AsyncClient
    router: ModelRouter
    repo: Repository
    authenticator: Authenticator
    rate_limiter: RateLimiter
    gate: ConcurrencyGate
    key_limiter: KeyConcurrencyLimiter
    alerter: Alerter
    settler: Settler
    exercise: object | None = None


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
        try:
            principal = await directory.authenticate(request, ctx)
            if principal.tenant_id:
                ctx = replace(
                    ctx,
                    settler=ctx.exercise.settler,
                    alerter=ctx.alerter.scoped(principal.tenant_id),
                )
        except GatewayError as exc:
            return _reject(log, start, exc)
        log.customer_id = str(principal.customer_id)
        log.key_id = str(principal.key_id)
        return await _handle(request, ctx, log, start, principal)
    except Exception:
        log.status = 500
        log.outcome = "gateway_error"
        log.error = "internal_error"
        log.latency_ms = _ms_since(start)
        log.emit(logging.ERROR, exc_info=True)
        return error_response(500, "Internal server error.", "api_error", "internal_error")


async def _handle(
    request: Request, ctx: ProxyContext, log: AccessLog, start: float, principal: Principal
) -> Response:
    try:
        body = await request.body()
    except ClientDisconnect:
        # The peer left during authentication or upload, before admission or a hold.
        return _client_disconnected(log, start)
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

    if ctx.settings.model_config_source == "database":
        try:
            route = ModelRouter(
                await directory.scoped_routes(request, principal, include_disabled=True)
            ).resolve(model)
        except GatewayError as exc:
            return _reject(log, start, exc)
        if route and not route.enabled:
            return _reject(log, start, catalog.unavailable())
    else:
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

    # Body reads and catalogue access may have waited across revocation or publication.
    try:
        if principal.tenant_id:
            async with ctx.exercise.primary() as db:
                current = await directory.lookup(db, principal.key_hash)
                if current != principal:
                    return _reject(log, start, invalid_api_key())
        else:
            current = await ctx.authenticator.lookup(principal.key_hash)
    except GatewayError as exc:
        return _reject(log, start, exc)
    if current is None:
        return _reject(log, start, invalid_api_key())
    principal = current
    if not principal.allows(route.id):
        return _reject(log, start, model_not_allowed(model))
    decision = ctx.rate_limiter.admit(
        principal.key_id, principal.rpm_limit, principal.customer_id, principal.customer_rpm
    )
    if not decision.allowed:
        if decision.customer:
            return _reject(
                log,
                start,
                GatewayError(
                    429,
                    "Customer RPM exceeded.",
                    "rate_limit_error",
                    "customer_rate_limit_exceeded",
                    {"Retry-After": str(decision.retry_after_seconds)},
                ),
            )
        return _reject(log, start, rate_limit_exceeded(decision.retry_after_seconds))
    # The body is changed only for a public id that differs from the upstream name, and to add
    # max_tokens when the client sent none (STAGE-4 decision 3).
    model_rewrite = route.upstream_model if route.upstream_model.lower() != model.lower() else None
    log.upstream_model = model_rewrite or model
    input_chars = count_request_chars(payload)
    prepared = prepare_request(body, payload, route, model_rewrite)
    body = prepared.body
    hold_micro = hold_amount_micro(body, prepared.hold_tokens_out, route)
    shared = ("customer", principal.customer_id)
    if not ctx.key_limiter.try_acquire(principal.key_id, principal.concurrency_limit):
        return _reject(log, start, concurrency_limit_exceeded())
    if not ctx.key_limiter.try_acquire(shared, principal.customer_concurrency):
        ctx.key_limiter.release(principal.key_id)
        return _reject(
            log,
            start,
            GatewayError(
                429,
                "Customer concurrency exceeded.",
                "rate_limit_error",
                "customer_concurrency_limit_exceeded",
                {"Retry-After": "1"},
            ),
        )
    admission = Admission(ctx.key_limiter, principal.key_id, shared)
    log.hold_micro = hold_micro
    try:
        details = (
            {"snapshot": directory.hold_snapshot(principal, route)} if principal.tenant_id else {}
        )
        if request.scope.get("app") and request.app.state.operating and not principal.tenant_id:
            from app.core.tenancy import binding

            meta = route.billing_metadata
            details = {
                "snapshot": dict(
                    owner=str(binding()),
                    key=str(principal.key_id),
                    model=route.id.lower(),
                    channel=meta["channel_id"],
                    revision=meta["config_revision"],
                    sale=str(meta["sale_version_id"]),
                    cost=str(meta["cost_version_id"]),
                    prices={
                        k: str(getattr(route, k))
                        for k in (
                            "price_input",
                            "price_cached",
                            "price_output",
                            "cost_input",
                            "cost_cached",
                            "cost_output",
                        )
                    },
                    pool=route.gate_key,
                    sent_model=route.upstream_model,
                    default_max_tokens=route.default_max_tokens,
                )
            }
        held = await ctx.settler.hold(log.request_id, principal.customer_id, hold_micro, **details)
    except BaseException:
        admission.release()
        raise
    if not held.ok:
        admission.release()
        log.available_micro = held.available_micro
        return _reject(log, start, insufficient_quota())
    # From here the access log line is written after settlement (it carries the charge).
    log.defer()

    meter = Meter(
        request_id=log.request_id,
        customer_id=principal.customer_id,
        key_id=principal.key_id,
        model=model,
        stream=stream,
        route=route,
        input_chars=input_chars,
    )
    handed_off = False
    try:
        response = await _admit_and_forward(
            request, ctx, log, start, principal, route, admission, meter, body, stream
        )
        # A relayed stream owns the admission and the meter from here on and settles both
        # when it ends.
        handed_off = isinstance(response, _RelayResponse)
        return response
    finally:
        if not handed_off:
            admission.release()
            # Shielded: a cancelled request (client gone) must still be recorded and settled.
            with anyio.CancelScope(shield=True):
                await meter.record(ctx.settings, ctx.settler, ctx.alerter, log)
            log.flush()


async def _admit_and_forward(
    request: Request,
    ctx: ProxyContext,
    log: AccessLog,
    start: float,
    principal: Principal,
    route: ModelConfig,
    admission: Admission,
    meter: Meter,
    body: bytes,
    stream: bool,
) -> Response:
    settings = ctx.settings
    capacity = route.max_concurrency or settings.gate_default_concurrency
    if isinstance(route, catalog.Snapshot):
        ctx.gate.configure(
            route.gate_key,
            capacity,
            route.physical_revision
            if principal.tenant_id
            else route.billing_metadata["config_revision"],
        )
    queue_start = time.monotonic()

    async def acquire() -> GateSlot:
        return await ctx.gate.acquire(
            route.gate_key, capacity, principal.customer_id, settings.queue_timeout_seconds
        )

    try:
        # Watch the client while queued: if it leaves, its place in the queue is given up.
        slot, disconnected = await _run_until_disconnect(request.receive, acquire)
    except GateTimeout:
        meter.outcome = metering.QUEUE_TIMEOUT
        log.queue_wait_ms = _ms_since(queue_start)
        log.gate_outcome = "timeout"
        return _reject(
            log, start, server_busy(settings.server_busy_retry_after_seconds), logging.WARNING
        )
    log.queue_wait_ms = _ms_since(queue_start)
    if slot is not None:
        admission.slot = slot
    if disconnected or slot is None:
        meter.outcome = metering.CLIENT_DISCONNECTED
        return _client_disconnected(log, start)
    log.gate_outcome = "queued" if slot.waited else "passed"
    # The key may have been revoked while we were queued: check again before forwarding.
    if slot.waited and not principal.tenant_id:
        try:
            refreshed = await ctx.authenticator.lookup(principal.key_hash)
        except GatewayError as exc:
            meter.outcome = metering.ROUTE_CHANGED
            return _reject(log, start, exc)
        if not refreshed:
            meter.outcome = metering.KEY_REVOKED
            return _reject(log, start, invalid_api_key())
        if not refreshed.allows(route.id):
            meter.outcome = metering.ROUTE_CHANGED
            return _reject(log, start, model_not_allowed(route.id))

    if principal.tenant_id:
        try:
            credential = await directory.final_credential(
                ctx.exercise, principal, route, log.request_id
            )
        except GatewayError as exc:
            meter.outcome = metering.ROUTE_CHANGED
            return _reject(log, start, exc)
    elif isinstance(route, catalog.Snapshot):
        try:
            current = ModelRouter(
                await directory.scoped_routes(request, principal, include_disabled=True)
            ).resolve(route.id)
        except GatewayError as exc:
            meter.outcome = metering.ROUTE_CHANGED
            return _reject(log, start, exc)
        if (
            not current
            or not current.enabled
            or (current.gate_key, current.upstream_model, current.upstream_url)
            != (route.gate_key, route.upstream_model, route.upstream_url)
        ):
            meter.outcome = metering.ROUTE_CHANGED
            error = (
                catalog.unavailable()
                if current
                else GatewayError(404, "模型不可用", "invalid_request_error", "model_not_found")
            )
            return _reject(log, start, error)
    if not principal.tenant_id and request.scope.get("app") and request.app.state.operating:
        from app.core.invitations import lock_admin
        from app.core.tenancy import binding
        from app.db.models import ApiKey, Customer, Tenant

        async with request.app.state.sessions.begin() as db:
            await lock_admin(db)
            tenant = await db.get(Tenant, binding(), with_for_update={"read": True})
            company = await db.get(Customer, principal.customer_id, with_for_update={"read": True})
            key = await db.get(ApiKey, principal.key_id, with_for_update={"read": True})
            if (
                not tenant
                or tenant.status != "active"
                or not company
                or company.status != "active"
                or not key
                or key.status != "active"
                or key.tenant_id != tenant.id
                or key.customer_id != company.id
            ):
                meter.outcome = metering.ROUTE_CHANGED
                return _reject(log, start, invalid_api_key())
            await ctx.exercise.dispatch(db, log.request_id, principal)
    headers = build_upstream_headers(
        credential if principal.tenant_id else settings.upstream_keys()[route.upstream_account],
        request.headers,
    )
    meter.forwarded = True
    if stream:
        return await _stream(
            request, ctx, log, start, route.upstream_url, body, headers, admission, meter
        )
    return await _non_stream(request, ctx, log, start, route.upstream_url, body, headers, meter)


async def _non_stream(
    request: Request,
    ctx: ProxyContext,
    log: AccessLog,
    start: float,
    url: str,
    body: bytes,
    headers: dict[str, str],
    meter: Meter,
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
    except (httpx.TimeoutException, TimeoutError, httpx.HTTPError) as exc:
        return _transport_failure(log, start, meter, exc)

    if disconnected or result is None:
        meter.outcome = metering.CLIENT_DISCONNECTED
        return _client_disconnected(log, start)

    response, content = result
    log.upstream_status = response.status_code
    log.upstream_request_id, log.upstream_header_request_id = upstream_request_ids(response.headers)
    if not response.is_success:
        meter.outcome = metering.UPSTREAM_ERROR
        return _upstream_error(ctx, log, start, response.status_code, content)

    def observe(obj: dict) -> None:
        meter.info.observe(obj)
        add_choice_chars(meter.output_chars, obj, "message")

    try:
        rewritten = rewrite_body(
            content, gateway_completion_id(log.request_id), meter.model, observe
        )
    except RewriteError:
        _apply_info(log, meter.info)
        meter.outcome = metering.UPSTREAM_BAD_RESPONSE
        return _bad_upstream_response(log, start, response.status_code)

    _apply_info(log, meter.info)
    meter.outcome = metering.COMPLETED
    log.status = response.status_code
    log.outcome = "completed"
    log.latency_ms = _ms_since(start)
    log.emit()
    # Content-Type goes in as a header, not media_type, so Starlette does not rewrite it.
    content_type = response.headers.get("content-type")
    return Response(
        content=rewritten,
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
    admission: Admission,
    meter: Meter,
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
    except httpx.HTTPError as exc:
        return _transport_failure(log, start, meter, exc)

    if disconnected or result is None:
        if result is not None:
            with anyio.CancelScope(shield=True):
                await result[0].aclose()
        meter.outcome = metering.CLIENT_DISCONNECTED
        return _client_disconnected(log, start)

    response, error_body = result
    log.upstream_status = response.status_code
    log.upstream_request_id, log.upstream_header_request_id = upstream_request_ids(response.headers)
    if error_body is not None:
        meter.outcome = metering.UPSTREAM_ERROR
        return _upstream_error(ctx, log, start, response.status_code, error_body)

    log.status = response.status_code
    meter.relaying = True
    return _RelayResponse(_StreamRelay(ctx, response, log, start, admission, meter))


# Appended when the upstream stream fails after output has started (STAGE-2-TASKS.md): the status
# line is already sent, so the error travels as an OpenAI-style event, followed by [DONE].
_STREAM_ERRORS = {
    "upstream_idle_timeout": ("The upstream model service stopped responding.", "upstream_timeout"),
    "upstream_stream_error": ("The upstream stream was interrupted.", "upstream_stream_error"),
    "upstream_stream_incomplete": (
        "The upstream stream ended unexpectedly.",
        "upstream_stream_error",
    ),
    "upstream_bad_chunk": (
        "The upstream stream returned invalid data.",
        "upstream_stream_error",
    ),
}


class _StreamRelay:
    """Relays the upstream SSE stream event by event, rewritten; observes usage on the side."""

    def __init__(
        self,
        ctx: ProxyContext,
        upstream: httpx.Response,
        log: AccessLog,
        start: float,
        admission: Admission,
        meter: Meter,
    ) -> None:
        self.ctx = ctx
        self.upstream = upstream
        self.log = log
        self.start = start
        self.admission = admission
        self.meter = meter
        self.outcome: str | None = None  # stays None if the client went away mid-stream
        self._finalized = False

        def observe(obj: dict) -> None:
            meter.info.observe(obj)
            add_choice_chars(meter.output_chars, obj, "delta")

        self.rewriter = SSERewriter(gateway_completion_id(log.request_id), meter.model, observe)

    async def iter_bytes(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self.upstream.aiter_bytes():
                if self.log.ttfb_ms is None:
                    self.log.ttfb_ms = _ms_since(self.start)
                out = self.rewriter.feed(chunk)
                if out:
                    yield out
            out = self.rewriter.finish()
            if out:
                yield out
        except RewriteError:
            self.outcome = "upstream_bad_chunk"
        except httpx.TimeoutException:
            self.outcome = "upstream_idle_timeout"
        except httpx.HTTPError:
            self.outcome = "upstream_stream_error"
        else:
            self.outcome = "completed" if self.rewriter.done else "upstream_stream_incomplete"
        if self.outcome != "completed":
            yield self._error_tail(self.outcome)

    @staticmethod
    def _error_tail(outcome: str) -> bytes:
        # Only whole events are ever sent, so the error always starts a fresh event.
        message, code = _STREAM_ERRORS[outcome]
        event = json.dumps(error_body(message, "api_error", code), separators=(",", ":"))
        return f"data: {event}\n\ndata: [DONE]\n\n".encode()

    async def finalize(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        try:
            # Closing the upstream response cancels the upstream request if it is still running.
            await self.upstream.aclose()
        finally:
            self.admission.release()
            log = self.log
            _apply_info(log, self.meter.info)
            log.outcome = self.outcome or "client_disconnected"
            log.latency_ms = _ms_since(self.start)
            if log.outcome == "completed":
                log.emit()
            else:
                log.error = log.outcome
                log.emit(logging.WARNING)
            self.meter.outcome = log.outcome
            ctx = self.ctx
            await self.meter.record(ctx.settings, ctx.settler, ctx.alerter, log)
            log.flush()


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


def _reject(
    log: AccessLog, start: float, error: GatewayError, level: int = logging.INFO
) -> Response:
    log.status = error.status_code
    log.outcome = "gateway_error"
    log.error = error.code
    log.latency_ms = _ms_since(start)
    log.emit(level)
    return error.to_response()


def _transport_failure(log: AccessLog, start: float, meter: Meter, exc: Exception) -> Response:
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        # Never reached the upstream.
        meter.forwarded = False
        meter.outcome = metering.UPSTREAM_UNREACHABLE
        error = (
            upstream_timeout_error()
            if isinstance(exc, httpx.ConnectTimeout)
            else (upstream_connection_error())
        )
    elif isinstance(exc, httpx.TimeoutException | TimeoutError):
        meter.outcome = metering.UPSTREAM_TIMEOUT
        error = upstream_timeout_error()
    else:
        meter.outcome = metering.UPSTREAM_FAILED  # failed after sending: reconcile
        error = upstream_connection_error()
    log.status = error.status_code
    log.outcome = "upstream_error"
    log.error = error.code
    log.latency_ms = _ms_since(start)
    log.emit(logging.WARNING)
    return error.to_response()


def _bad_upstream_response(log: AccessLog, start: float, upstream_status: int) -> Response:
    error = GatewayError(
        502,
        "The upstream service returned an invalid response.",
        "api_error",
        "upstream_bad_response",
    )
    log.status = error.status_code
    log.outcome = "upstream_error"
    log.error = error.code
    log.latency_ms = _ms_since(start)
    log.emit(logging.ERROR)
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
    if mapping.tag in ALERT_TAGS:
        ctx.alerter.notify(
            mapping.tag,
            {
                "request_id": log.request_id,
                "requested_model": log.requested_model,
                "upstream_model": log.upstream_model,
                "upstream_status": upstream_status,
                "upstream_request_id": log.upstream_request_id,
            },
        )
    return mapping.error.to_response()
