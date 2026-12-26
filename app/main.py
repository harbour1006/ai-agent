"""FastAPI entry point. Stage 1: local/intranet development only, never expose publicly."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import (
    access_policy,
    admin,
    auth,
    chat,
    console,
    health,
    models,
    platform,
    procurement,
    topups,
)
from app.api.admin import catalog, funds, insights, reads, writes
from app.config import Settings, get_settings
from app.core.alerts import Alerter
from app.core.auth import Authenticator
from app.core.billing import Settler
from app.core.errors import GatewayError, error_response
from app.core.gate import ConcurrencyGate, InMemoryConcurrencyGate, KeyConcurrencyLimiter
from app.core.logging import configure_logging
from app.core.login_limiter import LoginLimiter
from app.core.payments import Payments
from app.core.procurement import Resolver
from app.core.proxy import ProxyContext
from app.core.ratelimit import RateLimiter, SlidingWindowRateLimiter
from app.core.tenancy import verified
from app.db.repo import BalanceRepository, Repository
from app.db.session import create_engine, create_session_factory
from app.upstream.base import ModelRouter

REQUEST_ID_HEADER = "x-request-id"


class RequestIdMiddleware:
    """Assigns our own request id and returns it as ``x-request-id`` on every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        ctx = getattr(scope["app"].state, "proxy", None)
        if (
            ctx
            and ctx.settings.mock_payment_enabled
            and (scope.get("client") or ("",))[0] not in ("127.0.0.1", "::1")
        ):
            await error_response(403, "Local only.", "invalid_request_error", "local_only")(
                scope, receive, send
            )
            return
        request_id = f"req_{uuid.uuid4().hex}"
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
                if scope["path"].startswith("/api/"):
                    MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        from app.core.tenancy import operating_owner

        token = operating_owner.set(None)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            operating_owner.reset(token)


_STATUS_CODES = {404: "not_found", 405: "method_not_allowed"}


def create_app(
    settings: Settings | None = None,
    *,
    exercise=None,
    rate_limiter: RateLimiter | None = None,
    gate: ConcurrencyGate | None = None,
) -> FastAPI:
    """``rate_limiter`` / ``gate`` replace the in-memory defaults (tests inject clocks)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved = settings or get_settings()
        app.state.procurement = Resolver.load(resolved)
        configure_logging()
        engine = create_engine(resolved.database_url.get_secret_value())
        sessions = create_session_factory(engine)
        from app.core.operating import Operating

        operating = exercise if isinstance(exercise, Operating) else None
        if not operating:
            from sqlalchemy import inspect, select

            from app.db.models import OperatingScope

            async with sessions() as db:
                if await db.run_sync(
                    lambda s: inspect(s.connection()).has_table("operating_scopes")
                ) and await db.scalar(select(OperatingScope.tenant_id).limit(1)):
                    raise RuntimeError("EF database requires explicit operational binding")
        app.state.operating = operating
        app.state.exercise = exercise
        if exercise:
            sessions.configure(info={"exercise": exercise, "operating": operating})
        app.state.sessions = sessions
        app.state.web_origin = resolved.web_origin
        app.state.login_limiter = LoginLimiter()
        app.state.invite_limiter = LoginLimiter()
        repo = Repository(sessions)
        async with httpx.AsyncClient(
            trust_env=not (resolved.mock_payment_enabled or app.state.procurement)
        ) as client:
            alerter = Alerter(client, resolved.alert_webhook_url, resolved.alert_dedup_seconds)
            if exercise:
                await exercise.start(resolved, sessions, app.state.procurement, alerter)
            settler = Settler(BalanceRepository(sessions), alerter, resolved)
            # Single instance: no request of ours is in flight yet, so every held hold is stale.
            async with sessions() as db:
                compatible = await verified(db, active=False)
            if operating:
                settler = operating.settler
            elif compatible:
                await settler.recover()
                await settler.sweep(older_than_seconds=0)
                settler.start_sweeper()
            app.state.proxy = ProxyContext(
                settings=resolved,
                client=client,
                router=ModelRouter(resolved.models or []),
                repo=repo,
                authenticator=Authenticator(
                    repo, resolved.last_used_update_interval_seconds, alerter=alerter
                ),
                rate_limiter=rate_limiter or SlidingWindowRateLimiter(),
                gate=gate or InMemoryConcurrencyGate(),
                key_limiter=KeyConcurrencyLimiter(),
                alerter=alerter,
                settler=settler,
                exercise=exercise,
            )
            monitor = None
            if compatible and resolved.mock_payment_enabled:
                app.state.payments = operating or Payments(sessions, resolved, alerter)
                app.state.balances = (
                    operating.balances if operating else BalanceRepository(sessions)
                )
                if not getattr(app.state, "mock_routes", False):
                    app.include_router(topups.router)
                    app.state.mock_routes = True
                monitor = asyncio.create_task(topups.monitor(app.state.payments))
            try:
                yield
            finally:
                if monitor:
                    monitor.cancel()
                    await asyncio.gather(monitor, return_exceptions=True)
                if exercise:
                    await exercise.close()
                await settler.aclose()
                await alerter.aclose()
                await engine.dispose()

    app = FastAPI(
        title="Model Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(platform.router)
    app.include_router(procurement.router)
    app.include_router(admin.router)
    app.include_router(access_policy.router)
    app.include_router(console.router)
    app.include_router(funds.router)
    app.include_router(insights.router)
    app.include_router(catalog.router)
    app.include_router(reads.router)
    app.include_router(writes.router)
    app.include_router(chat.router)
    app.include_router(models.router)

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(_: Request, exc: GatewayError) -> JSONResponse:
        return exc.to_response()

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return error_response(
            exc.status_code,
            str(exc.detail),
            "invalid_request_error",
            _STATUS_CODES.get(exc.status_code),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(400, "Invalid request.", "invalid_request_error", "invalid_request")

    return app


app = create_app()
