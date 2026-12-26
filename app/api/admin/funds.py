"""8D read-only projections and independently authorized money commands."""

from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from app.api.admin import forbidden, missing, no_store
from app.api.admin.reads import CustomerFilters, Reader
from app.api.admin.writes import _token
from app.api.auth import require_csrf
from app.api.auth.sessions import authenticated
from app.core import funds, overview
from app.core.errors import GatewayError
from app.core.invitations import lock_admin
from app.db import admin_queries
from app.db.models import (
    AuditEvent,
    BalanceHold,
    Customer,
    LedgerEntry,
    PaymentCallback,
    TopupOrder,
)
from app.db.repo import LedgerError


async def database_guard():
    try:
        yield
    except SQLAlchemyError:
        raise GatewayError(
            503, "资金数据暂不可用，请稍后核查", "server_error", "funds_unavailable"
        ) from None


router = APIRouter(prefix="/api/admin", dependencies=[Depends(no_store), Depends(database_guard)])
SH = overview.BEIJING


def mock(request):
    from app.core.tenancy import operating_owner

    runtime = request.app.state.operating
    return request.app.state.proxy.settings.mock_payment_enabled and (
        not runtime or operating_owner.get() in runtime.active
    )


class History(BaseModel, extra="forbid"):
    page: int = Field(1, ge=1, le=1000000)
    page_size: int = Field(20, ge=1, le=100)
    date_from: date | None = None
    date_to: date | None = None

    def window(self, query, column, exact=False):
        if exact and not (self.date_from or self.date_to):
            return query
        end = self.date_to or datetime.now(SH).date()
        if end.year in (1, 9999):
            raise GatewayError(400, "日期范围无效", "invalid_request_error", "invalid_date")
        start = self.date_from or end - timedelta(days=6)
        interval = overview.Period.resolve(start, end)
        return query.where(column >= interval.start, column < interval.end)


class LedgerFilters(History):
    customer_id: UUID | None = None
    entry_id: UUID | None = None
    entry_type: Literal["credit", "debit", "topup", "charge", "reversal"] | None = None
    request_id: str | None = Field(None, max_length=64, pattern="^[a-zA-Z0-9_-]+$")
    order_id: UUID | None = None


class HoldFilters(History):
    customer_id: UUID | None = None
    request_id: str | None = Field(None, max_length=64, pattern="^[a-zA-Z0-9_-]+$")
    status: Literal["held", "settled", "released"] | None = None


class OrderFilters(History):
    customer_id: UUID | None = None
    order_id: UUID | None = None
    status: Literal["pending", "paid", "closed"] | None = None


class CallbackFilters(History):
    order_id: UUID | None = None
    unlinked: bool = False


def page(params, total, items, enabled):
    return dict(
        page=params.page, page_size=params.page_size, total=total, items=items, mock_enabled=enabled
    )


async def fetch(db, query, params):
    total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    rows = (
        await db.execute(query.limit(params.page_size).offset((params.page - 1) * params.page_size))
    ).all()
    return total, rows


@router.get("/funds")
async def accounts(request: Request, actor: Reader, params: Annotated[CustomerFilters, Query()]):
    async with request.app.state.sessions() as db:
        total, rows = await admin_queries.page_rows(
            db, admin_queries.customers(actor.tenant_id), Customer, **params.model_dump()
        )
        return page(
            params, total, [funds.account(c, b, mock(request)) for c, b in rows], mock(request)
        )


@router.get("/funds/{customer_id}")
async def account(request: Request, actor: Reader, customer_id: UUID):
    async with request.app.state.sessions() as db:
        view, _ = await funds.inspect_account(db, customer_id, mock(request))
        return view


def ledger_query():
    reverse = aliased(LedgerEntry)
    return (
        select(LedgerEntry, reverse.id)
        .outerjoin(
            reverse,
            (reverse.reverses_entry_id == LedgerEntry.id)
            & (reverse.customer_id == LedgerEntry.customer_id),
        )
        .where(LedgerEntry.customer_id.in_(admin_queries.legacy_enterprises()))
        .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
    )


async def ledger_items(db, rows, actor):
    finance = actor.role != "operator"
    sources = {}
    if finance and rows:
        query = select(AuditEvent.object_id, AuditEvent.details).where(
            AuditEvent.identity_scope == str(actor.tenant_id),
            AuditEvent.object_type == "ledger_entry",
            AuditEvent.object_id.in_([str(e.id) for e, _ in rows]),
            AuditEvent.result == "success",
        )
        sources = {
            i: d.get("source")
            for i, d in await db.execute(query)
            if d.get("source") in ("web", "cli")
        }
    items = [funds.ledger_item(e, r, finance, sources.get(str(e.id))) for e, r in rows]
    if actor.funds_open and not finance:
        for item in items:
            item.pop("request_id", None)
    return items


@router.get("/ledger")
async def ledger(request: Request, actor: Reader, params: Annotated[LedgerFilters, Query()]):
    if actor.funds_open and actor.role == "operator" and params.request_id:
        raise forbidden()
    e = LedgerEntry
    query = params.window(
        ledger_query(), e.created_at, params.entry_id or params.order_id or params.request_id
    )
    for field, value in [
        (e.id, params.entry_id),
        (e.customer_id, params.customer_id),
        (e.topup_order_id, params.order_id),
        (e.request_id, params.request_id),
        (e.entry_type, params.entry_type),
    ]:
        if value is not None:
            query = query.where(field == value)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query, params)
        return page(params, total, await ledger_items(db, rows, actor), mock(request))


@router.get("/ledger/{entry_id}")
async def ledger_detail(request: Request, actor: Reader, entry_id: UUID):
    async with request.app.state.sessions() as db:
        row = (await db.execute(ledger_query().where(LedgerEntry.id == entry_id))).one_or_none()
        if not row:
            raise missing()
        return (await ledger_items(db, [row], actor))[0]


@router.get("/holds")
async def holds(request: Request, actor: Reader, params: Annotated[HoldFilters, Query()]):
    if actor.funds_open and actor.role == "operator" and params.request_id:
        raise forbidden()
    h = BalanceHold
    query = params.window(
        select(h).where(h.customer_id.in_(admin_queries.legacy_enterprises())),
        h.created_at,
        params.request_id or params.status == "held",
    )
    for field, value in [
        (h.customer_id, params.customer_id),
        (h.request_id, params.request_id),
        (h.status, params.status),
    ]:
        if value is not None:
            query = query.where(field == value)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query.order_by(h.created_at.desc(), h.request_id), params)
        items = []
        for (row,) in rows:
            recovery = None
            if row.status == "held":
                recovery = (
                    "pending"
                    if request.app.state.proxy.settler.pending_recovery(row.request_id)
                    else "unknown"
                )
            items.append(
                dict(
                    request_id=row.request_id,
                    customer_id=row.customer_id,
                    status=row.status,
                    amount=funds.yuan(row.amount_micro),
                    created_at=row.created_at,
                    closed_at=row.closed_at,
                    recovery=recovery,
                )
            )
        if actor.funds_open and actor.role == "operator":
            for item in items:
                item.pop("request_id", None)
                item.pop("recovery", None)
        return page(params, total, items, mock(request))


async def execute(request, cmd):
    require_csrf(request)
    try:
        async with request.app.state.sessions.begin() as db:
            if db.get_bind().dialect.name == "sqlite":
                await lock_admin(db)
            actor, _, _ = await authenticated(request, db)
            if actor.role not in ("super_admin", "finance"):
                raise forbidden()
            token = _token(request) if isinstance(cmd, funds.Submission) else None
            return await funds.adjust(db, actor, cmd, mock(request), token)
    except LedgerError:
        raise funds.conflict() from None
    except (SQLAlchemyError, RuntimeError):
        raise GatewayError(500, "操作未确认，请核查流水", "server_error", "funds_failed") from None


@router.post("/funds/preview")
async def preview(request: Request, body: funds.Adjustment):
    return await execute(request, body)


@router.post("/funds/commit")
async def commit(request: Request, body: funds.Submission):
    return await execute(request, body)


def order_query():
    rev = aliased(LedgerEntry)
    return (
        select(TopupOrder, LedgerEntry, rev.id)
        .outerjoin(LedgerEntry, LedgerEntry.topup_order_id == TopupOrder.id)
        .outerjoin(rev, rev.reverses_entry_id == LedgerEntry.id)
        .where(
            TopupOrder.channel == "mock",
            TopupOrder.customer_id.in_(admin_queries.legacy_enterprises()),
        )
        .order_by(TopupOrder.created_at.desc(), TopupOrder.id)
    )


def mask(value):
    return "***" + value[-4:] if value and len(value) > 4 else None


def order_view(row, actor):
    o, e, rev = row
    paid = o.status == "paid"
    correct = bool(
        e
        and e.customer_id == o.customer_id
        and e.amount_micro == o.amount_micro
        and e.entry_type == "topup"
    )
    result = dict(
        id=o.id,
        customer_id=o.customer_id,
        amount=funds.yuan(o.amount_micro),
        currency=o.currency,
        channel=o.channel,
        status=o.status,
        created_at=o.created_at,
        closed_at=o.closed_at,
        expires_at=o.expires_at,
        paid_at=o.paid_at,
        credited_at=o.credited_at,
        entry_id=e.id if correct else None,
        reversed_by=rev if correct else None,
        consistent=(correct and bool(o.credited_at and o.paid_at))
        if paid
        else not (e or o.credited_at or o.paid_at),
    )
    if actor.role != "operator":
        result["transaction_id"] = mask(o.transaction_id)
    return result


@router.get("/orders")
async def orders(request: Request, actor: Reader, params: Annotated[OrderFilters, Query()]):
    if not mock(request):
        raise missing()
    o = TopupOrder
    query = params.window(order_query(), o.created_at, params.order_id)
    for field, value in [
        (o.customer_id, params.customer_id),
        (o.id, params.order_id),
        (o.status, params.status),
    ]:
        if value is not None:
            query = query.where(field == value)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query, params)
        return page(params, total, [order_view(r, actor) for r in rows], True)


@router.get("/orders/{order_id}")
async def order_detail(request: Request, actor: Reader, order_id: UUID):
    if not mock(request):
        raise missing()
    async with request.app.state.sessions() as db:
        row = (await db.execute(order_query().where(TopupOrder.id == order_id))).one_or_none()
        if not row:
            raise missing()
        return order_view(row, actor)


@router.get("/payment-callbacks")
async def callbacks(request: Request, actor: Reader, params: Annotated[CallbackFilters, Query()]):
    if not mock(request):
        raise missing()
    if actor.role == "operator":
        raise forbidden()
    cb = PaymentCallback
    linked = and_(
        cb.verified,
        cb.result.in_(["credited", "duplicate"]),
        cb.order_id == TopupOrder.id,
        TopupOrder.customer_id.in_(admin_queries.legacy_enterprises()),
        TopupOrder.channel == "mock",
    )
    query = (
        select(
            cb.id,
            cb.received_at,
            cb.verified,
            cb.result,
            cb.event_id,
            cb.transaction_id,
            TopupOrder.id.label("order_id"),
        )
        .outerjoin(TopupOrder, linked)
        .where(cb.channel == "mock")
    )
    # Unknown notifications have no tenant evidence. Keep historical single-copy
    # diagnostics only until a second enterprise scope is present.
    mixed = select(Customer.id).where(Customer.tenant_id != actor.tenant_id).exists()
    query = query.where(
        TopupOrder.id.is_not(None) if actor.funds_open else (~mixed | TopupOrder.id.is_not(None))
    )
    if params.unlinked:
        query = query.where(TopupOrder.id.is_(None))
    if params.order_id:
        query = query.where(TopupOrder.id == params.order_id)
    query = params.window(query, cb.received_at, params.order_id)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query.order_by(cb.received_at.desc(), cb.id), params)
        items = [
            dict(
                id=r.id,
                received_at=r.received_at,
                verified=r.verified,
                result=r.result,
                order_id=r.order_id,
                event_id=mask(r.event_id) if r.order_id else None,
                transaction_id=mask(r.transaction_id) if r.order_id else None,
            )
            for r in rows
        ]
        return page(params, total, items, True)
