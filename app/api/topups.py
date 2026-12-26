"""Local-only mock checkout. URL fragments never travel in HTTP access logs."""

import asyncio
import hmac
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import HTMLResponse, JSONResponse

from app.config import Settings
from app.core.errors import GatewayError
from app.core.payments import Payments
from app.db.models import TopupOrder

router = APIRouter()
logger = logging.getLogger("gateway.checkout")
PAGE = Path(__file__).with_name("checkout.html").read_text(encoding="utf-8")


class Amount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: str


def _token(settings: Settings, order_id: UUID) -> str:
    return hmac.digest(
        settings.mock_payment_secret.get_secret_value().encode(),
        f"checkout:{order_id}".encode(),
        "sha256",
    ).hex()


def payment_url(settings: Settings, order: TopupOrder) -> str:
    return f"{settings.mock_base_url}/mock/checkout/{order.id}#{_token(settings, order.id)}"


def _view(order: TopupOrder) -> dict:
    return {
        "order_id": str(order.id),
        "amount": f"{Decimal(order.amount_micro) / 1000000:.2f}",
        "currency": order.currency,
        "status": order.status,
        "expires_at": order.expires_at.replace(tzinfo=UTC).isoformat(),
    }


async def principal_for(request, permission):
    from app.core.directory import authenticate
    from app.core.tenancy import binding
    from app.db.models import FundsGrant

    principal = await authenticate(request, request.app.state.proxy)
    runtime = request.app.state.operating
    if principal.tenant_id:
        if not runtime:
            raise GatewayError(403, "无权操作", "permission_error", "forbidden")
        async with runtime.primary() as db:
            grant = await db.get(FundsGrant, principal.customer_id)
            if (
                not grant
                or grant.tenant_id != principal.tenant_id
                or not getattr(grant, permission)
            ):
                raise GatewayError(403, "无权操作", "permission_error", "forbidden")
    return principal, principal.tenant_id or binding()


@router.post("/v1/topups")
async def create(request: Request, body: Amount) -> JSONResponse:
    ctx = request.app.state.proxy
    principal, owner = await principal_for(request, "allow_topup")
    payments = request.app.state.payments
    if request.app.state.operating:
        payments = payments.current(owner)
    order = await payments.create(
        principal.customer_id, principal.key_id, body.amount, request.headers.get("idempotency-key")
    )
    return JSONResponse(
        {**_view(order), "payment_url": payment_url(ctx.settings, order)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/topups/{order_id}")
async def get(request: Request, order_id: UUID) -> dict:
    principal, owner = await principal_for(request, "allow_topup")
    service = request.app.state.payments
    if request.app.state.operating:
        service = await service.original(order_id, owner, principal.customer_id)
        if service.owner != owner:
            raise GatewayError(404, "订单不可用", "invalid_request_error", "order_not_found")
    return _view(await service.get(order_id, principal.customer_id))


@router.get("/v1/balance")
async def balance(request: Request) -> dict:
    principal, _ = await principal_for(request, "allow_balance")
    view = await request.app.state.balances.balance(principal.customer_id)
    amounts = {
        key: f"{Decimal(getattr(view, key + '_micro')) / 1000000:.6f}"
        for key in ("balance", "reserved", "available")
    }
    return {"currency": "CNY", **amounts}


@router.post("/payments/mock/notify")
async def notify(request: Request) -> dict:
    await request.app.state.payments.notify(
        await request.body(), request.headers.get("x-mock-signature", "")
    )
    return {"ok": True}


@router.get("/mock/checkout/{order_id}")
async def checkout(order_id: UUID) -> HTMLResponse:
    return HTMLResponse(
        PAGE,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'",
        },
    )


@router.post("/mock/checkout/{order_id}/{action}")
async def act(request: Request, order_id: UUID, action: str) -> dict:
    from app.core.tenancy import verified

    async with request.app.state.sessions() as db:
        if not request.app.state.operating and not await verified(db):
            raise GatewayError(403, "不可用", "permission_error", "forbidden")
    ctx = request.app.state.proxy
    payments: Payments = request.app.state.payments
    supplied = request.headers.get("x-checkout-token", "").encode()
    if not hmac.compare_digest(supplied, _token(ctx.settings, order_id).encode()):
        raise GatewayError(403, "Invalid checkout link.", "invalid_request_error", "invalid_link")
    if request.app.state.operating:
        payments = await payments.original(order_id)
        async with payments.sessions() as db:
            if not await db.scalar(payments.scope()):
                raise GatewayError(403, "不可用", "permission_error", "forbidden")
            order = await payments.get(order_id)
            await payments._active(db, order.customer_id)
    else:
        order = await payments.get(order_id)
    if order.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise GatewayError(410, "Expired checkout link.", "invalid_request_error", "expired_link")
    if action == "cancel":
        order = await payments.cancel(order_id)
    elif action == "pay" and order.status == "pending":
        raw, signature = await payments.pay(order_id)
        try:
            response = await ctx.client.post(
                ctx.settings.mock_base_url + "/payments/mock/notify",
                content=raw,
                headers={"X-Mock-Signature": signature, "Content-Type": "application/json"},
                timeout=5,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.error(
                "mock_callback_delivery_failed", extra={"fields": {"order_id": str(order_id)}}
            )
        order = await payments.get(order_id)
    elif action not in ("pay", "status"):
        raise GatewayError(404, "Unknown action.", "invalid_request_error", "not_found")
    data = _view(order)
    if order.status == "pending":
        async with payments.sessions() as session:
            tx = await payments.channel.query(session, order_id)
            if tx.status == "paid":
                data["status"] = "waiting"
    return data


async def monitor(payments: Payments) -> None:
    while True:
        try:
            await payments.scan()
        except Exception as exc:
            logger.error("payment_scan_failed", extra={"fields": {"exc_type": type(exc).__name__}})
        await asyncio.sleep(60)
