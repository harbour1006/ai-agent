"""Web console: identity comes exclusively from an active customer session."""

import hashlib
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.access_policy import Confirmation, active_keys, conflict
from app.api.admin import forbidden, missing, no_store
from app.api.admin.funds import History, fetch
from app.api.admin.writes import NewCustomer, _token
from app.api.auth import current_user, require_csrf
from app.api.auth.sessions import authenticated
from app.api.topups import payment_url
from app.config import DEFAULT_KEY_CONCURRENCY_LIMIT, DEFAULT_KEY_RPM_LIMIT
from app.core import catalog, tenancy
from app.core import console as views
from app.core import directory as scoped
from app.core.admin_operations import AdminOperations
from app.core.audit import record_audit
from app.core.errors import GatewayError
from app.core.invitations import lock_admin
from app.core.margin import utc
from app.core.overview import Period, yuan
from app.core.payments import _amount_micro
from app.db import admin_queries
from app.db.models import (
    ApiKey,
    BalanceHold,
    Customer,
    CustomerBalance,
    CustomerPolicy,
    LedgerEntry,
    TopupOrder,
    UsageRecord,
    utcnow,
)
from app.db.repo import ManagementConflict, NotFoundError


async def customer(request: Request):
    user = await current_user(request)
    if user.role != "customer" or not user.customer_id:
        raise forbidden()
    if {"customer_id", "role", "operator", "permissions"} & set(request.query_params):
        raise GatewayError(400, "不接受身份覆盖参数", "invalid_request_error", "invalid_request")
    request.state.enterprise_actor = user
    return user.customer_id


async def guard():
    try:
        yield
    except ManagementConflict:
        raise conflict("超出客户授权或有效 Key 数量上限") from None
    except NotFoundError:
        raise missing() from None
    except (SQLAlchemyError, RuntimeError):
        raise GatewayError(
            503, "服务暂不可用，请刷新核实", "server_error", "console_unavailable"
        ) from None


router = APIRouter(
    prefix="/api/console", dependencies=[Depends(no_store), Depends(guard), Depends(customer)]
)
CID = Annotated[UUID, Depends(customer)]


@asynccontextmanager
async def transaction(request, cid, *, directory=False):
    require_csrf(request)
    async with request.app.state.sessions.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            await lock_admin(db)
        principal = request.state.enterprise_actor
        await db.get(tenancy.Tenant, principal.tenant_id, with_for_update={"read": True})
        models = (
            await tenancy.grant_ids(principal, request, db)
            if directory and principal.business_open
            else []
        )
        owner = await db.scalar(
            select(Customer)
            .where(Customer.id == cid, Customer.tenant_id == principal.tenant_id)
            .with_for_update()
        )
        if not owner or owner.status != "active":
            raise forbidden()
        actor, _, _ = await authenticated(request, db)
        if actor.role != "customer" or actor.customer_id != cid or actor.id != principal.id:
            raise forbidden()
        if directory and not actor.business_open:
            models = await tenancy.grant_ids(actor, request, db)
        yield db, AdminOperations(db, actor, models)


def page(params, total, items):
    return dict(items=items, total=total, page=params.page, page_size=params.page_size)


async def wallet(db, cid, request):
    balance = await db.get(CustomerBalance, cid)
    if not balance:
        raise GatewayError(503, "账户暂不可用", "server_error", "balance_unavailable")
    return dict(
        balance=yuan(balance.balance_micro),
        reserved=yuan(balance.reserved_micro),
        available=yuan(balance.balance_micro - balance.reserved_micro),
        checked_at=utcnow(),
        mock_enabled=request.app.state.proxy.settings.mock_payment_enabled
        and (
            not request.app.state.operating
            or request.state.enterprise_actor.tenant_id in request.app.state.operating.active
        ),
    )


@router.get("/balance")
async def balance(request: Request, cid: CID):
    async with request.app.state.sessions() as db:
        return await wallet(db, cid, request)


@router.get("/overview")
async def overview(request: Request, cid: CID):
    interval = Period.resolve(None, None)
    actor = request.state.enterprise_actor
    async with request.app.state.sessions() as db:
        routes = (
            await scoped.routes(db, actor.tenant_id, management=True)
            if actor.directory_open
            else await catalog.routes(request)
        )
        name = await db.scalar(select(Customer.name).where(Customer.id == cid))
        policy = await db.get(CustomerPolicy, cid)
        keys = await active_keys(db, cid, request.state.enterprise_actor.tenant_id)
        key_count = len(keys)
        if actor.directory_open:
            marked = await scoped.purpose(db, actor.tenant_id, [k.id for k in keys])
            keys = [k for k in keys if k.id in marked]
            if not await scoped.confirmed(db, actor.tenant_id, policy):
                routes = []
        count = await db.scalar(
            select(func.count(UsageRecord.id)).where(
                UsageRecord.customer_id == cid,
                UsageRecord.started_at >= interval.start,
                UsageRecord.started_at < interval.end,
            )
        )
        charged, reversed_micro = await admin_queries.consumption(
            db, interval.start, interval.end, cid
        )
        recent = (await db.execute(views.usage_query(cid).limit(5))).all()
        return dict(
            **await wallet(db, cid, request),
            customer_id=cid,
            name=name,
            self_service=bool(policy and policy.self_service),
            active_keys=key_count,
            max_keys=policy.max_keys if policy else None,
            remaining_keys=max(0, policy.max_keys - key_count) if policy else None,
            rpm_limit=policy.rpm_limit if policy else None,
            concurrency_limit=policy.concurrency_limit if policy else None,
            today=dict(requests=count, net_consumption=yuan(charged - reversed_micro)),
            recent=[
                views.usage_view(r, request.app.state.proxy.settings.billing_effective_at)
                for r in recent
            ],
            model_count=len(views.model_views(routes, policy, keys)),
        )


async def own_key(db, cid, key_id, tenant_id, *, lock=False):
    query = select(ApiKey).where(
        ApiKey.tenant_id == tenant_id, ApiKey.customer_id == cid, ApiKey.id == key_id
    )
    key = await db.scalar(query.with_for_update() if lock else query)
    if not key:
        raise missing()
    return key


@router.get("/models")
async def models(request: Request, cid: CID, key_id: UUID | None = None):
    async with request.app.state.sessions() as db:
        keys = (
            [await own_key(db, cid, key_id, request.state.enterprise_actor.tenant_id)]
            if key_id
            else await active_keys(db, cid, request.state.enterprise_actor.tenant_id)
        )
        policy = await db.get(CustomerPolicy, cid)
        actor = request.state.enterprise_actor
        if actor.directory_open:
            if not await scoped.confirmed(db, actor.tenant_id, policy):
                return {"items": []}
            marked = await scoped.purpose(db, actor.tenant_id, [k.id for k in keys])
            return {
                "items": views.model_views(
                    await scoped.routes(db, actor.tenant_id, management=True),
                    policy,
                    [k for k in keys if k.id in marked],
                    bool(key_id),
                )
            }
    return {"items": views.model_views(await catalog.routes(request), policy, keys, bool(key_id))}


@router.get("/guide")
async def guide(request: Request, cid: CID):
    return {"base_url": request.app.state.proxy.settings.console_api_base_url or None}


class KeyList(History):
    status: Literal["active", "revoked"] | None = None


@router.get("/key-summary")
async def key_summary(request: Request, cid: CID):
    actor = request.state.enterprise_actor
    async with request.app.state.sessions() as db:
        policy = await db.scalar(
            select(CustomerPolicy).where(
                CustomerPolicy.customer_id == cid, CustomerPolicy.tenant_id == actor.tenant_id
            )
        )
        total = len(await active_keys(db, cid, request.state.enterprise_actor.tenant_id))
        allowed = {m.lower() for m in policy.allowed_models} if policy else set()
        reviewed = not actor.directory_open or await scoped.confirmed(db, actor.tenant_id, policy)
        if not reviewed:
            allowed.clear()
        models = await tenancy.grant_ids(actor, request, db)
        return dict(
            **({"confirmed": reviewed} if actor.directory_open else {}),
            self_service=bool(reviewed and policy and policy.self_service),
            active_keys=total,
            max_keys=policy.max_keys if policy else None,
            rpm_limit=policy.rpm_limit if policy else None,
            concurrency_limit=policy.concurrency_limit if policy else None,
            remaining_keys=max(0, policy.max_keys - total) if policy else None,
            allowed_models=[m for m in models if m.lower() in allowed],
        )


@router.get("/api-keys")
async def keys(request: Request, cid: CID, params: Annotated[KeyList, Query()]):
    query = (
        select(ApiKey)
        .where(
            ApiKey.customer_id == cid, ApiKey.tenant_id == request.state.enterprise_actor.tenant_id
        )
        .order_by(ApiKey.created_at.desc(), ApiKey.id)
    )
    if params.status:
        query = query.where(ApiKey.status == params.status)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query, params)
        actor = request.state.enterprise_actor
        if actor.directory_open:
            marked = await scoped.purpose(db, actor.tenant_id, [r[0].id for r in rows])
            return page(
                params,
                total,
                [
                    views.key_view(k)
                    | {("ef_callable" if actor.funds_open else "exercise_callable"): k.id in marked}
                    for (k,) in rows
                ],
            )
        return page(params, total, [views.key_view(k) for (k,) in rows])


@router.get("/api-keys/{key_id}")
async def key_detail(request: Request, cid: CID, key_id: UUID):
    async with request.app.state.sessions() as db:
        return views.key_view(
            await own_key(db, cid, key_id, request.state.enterprise_actor.tenant_id)
        )


@router.get("/exercise-account")
async def exercise_account(request: Request, cid: CID):
    actor = request.state.enterprise_actor
    if not actor.directory_open:
        raise forbidden()
    return await request.app.state.exercise.account(actor.tenant_id, cid)


class Issue(NewCustomer):
    allowed_models: list[str] = Field(min_length=1)


async def writable(db, cid, owner):
    policy = await db.scalar(
        select(CustomerPolicy).where(
            CustomerPolicy.customer_id == cid, CustomerPolicy.tenant_id == owner
        )
    )
    if not policy or not policy.self_service:
        raise forbidden()
    return policy


@router.post("/api-keys")
async def issue(request: Request, cid: CID, body: Issue):
    async with transaction(request, cid, directory=True) as (db, ops):
        policy = await writable(db, cid, ops.actor.tenant_id)
        names = list(dict.fromkeys(m.lower() for m in body.allowed_models))
        record = await ops._submission(
            "console.issue",
            _token(request),
            {"customer": str(cid), "name": body.name, "models": sorted(names)},
        )
        if record.resource_id:
            key = await own_key(db, cid, record.resource_id, ops.actor.tenant_id)
            return dict(id=key.id, plaintext=None, replayed=True)
        if "*" in names or not set(names) <= {m.lower() for m in policy.allowed_models}:
            raise forbidden()
        models = ops._allowed(names, [])
        key, plaintext = await ops.changes.issue_key(
            cid,
            body.name,
            models,
            min(DEFAULT_KEY_RPM_LIMIT, policy.rpm_limit),
            min(DEFAULT_KEY_CONCURRENCY_LIMIT, policy.concurrency_limit),
        )
        record.resource_id = key.id
        db.add(record)
        return dict(id=key.id, plaintext=plaintext, replayed=False)


@router.post("/api-keys/{key_id}/revoke")
async def revoke(request: Request, cid: CID, key_id: UUID, body: Confirmation):
    async with transaction(request, cid) as (db, ops):
        key = await own_key(db, cid, key_id, ops.actor.tenant_id, lock=True)
        await writable(db, cid, ops.actor.tenant_id)
        record = await ops._submission(
            "console.revoke", _token(request), {"customer": str(cid), "key": str(key_id)}
        )
        if record.resource_id:
            return dict(id=key.id, replayed=True)
        if key.status != "active":
            raise conflict("Key 已吊销")
        key.status = "revoked"
        key.revoked_at = utcnow()
        record_audit(
            db,
            str(ops.actor.id),
            "key.revoke",
            "key",
            key.id,
            {"source": "web", "customer_id": str(cid)},
        )
        record.resource_id = key.id
        db.add(record)
        return dict(id=key.id, replayed=False)


class UsageFilters(History):
    key_id: UUID | None = None
    model: str | None = Field(None, max_length=200)
    outcome: (
        Literal[
            "completed",
            "client_disconnected",
            "queue_timeout",
            "key_revoked",
            "route_changed",
            "timeout",
            "failed",
        ]
        | None
    ) = None
    stream: bool | None = None
    request_id: str | None = Field(None, max_length=64, pattern="^[A-Za-z0-9_-]+$")


@router.get("/usage")
async def usage(request: Request, cid: CID, params: Annotated[UsageFilters, Query()]):
    u = UsageRecord
    query = params.window(views.usage_query(cid), u.started_at, params.request_id)
    for field, value in [
        (u.key_id, params.key_id),
        (u.model, params.model),
        (views.outcome(), params.outcome),
        (u.stream, params.stream),
        (u.request_id, params.request_id),
    ]:
        if value is not None:
            query = query.where(field == value)
    async with request.app.state.sessions() as db:
        if params.key_id:
            await own_key(db, cid, params.key_id, request.state.enterprise_actor.tenant_id)
        total, rows = await fetch(db, query, params)
        completed = await db.scalar(
            select(func.count()).select_from(
                query.where(u.outcome == "completed").order_by(None).subquery()
            )
        )
        return dict(
            **page(
                params,
                total,
                [
                    views.usage_view(r, request.app.state.proxy.settings.billing_effective_at)
                    for r in rows
                ],
            ),
            completed=completed,
        )


@router.get("/usage/{usage_id}")
async def usage_detail(request: Request, cid: CID, usage_id: UUID):
    async with request.app.state.sessions() as db:
        row = (
            await db.execute(views.usage_query(cid).where(UsageRecord.id == usage_id))
        ).one_or_none()
        if not row:
            raise missing()
        return views.usage_view(row, request.app.state.proxy.settings.billing_effective_at)


class LedgerFilters(History):
    entry_id: UUID | None = None
    entry_type: Literal["charge", "credit", "debit", "topup", "reversal"] | None = None
    request_id: str | None = Field(None, max_length=64, pattern="^[A-Za-z0-9_-]+$")
    order_id: UUID | None = None


@router.get("/ledger")
async def ledger(request: Request, cid: CID, params: Annotated[LedgerFilters, Query()]):
    e = LedgerEntry
    query = params.window(
        views.ledger_query(cid),
        e.created_at,
        params.entry_id or params.order_id or params.request_id,
    )
    for field, value in [
        (e.id, params.entry_id),
        (e.entry_type, params.entry_type),
        (UsageRecord.request_id, params.request_id),
        (TopupOrder.id, params.order_id),
    ]:
        if value is not None:
            query = query.where(field == value)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query, params)
        return page(params, total, [views.ledger_view(r) for r in rows])


@router.get("/ledger/{entry_id}")
async def ledger_detail(request: Request, cid: CID, entry_id: UUID):
    async with request.app.state.sessions() as db:
        row = (
            await db.execute(views.ledger_query(cid).where(LedgerEntry.id == entry_id))
        ).one_or_none()
        if not row:
            raise missing()
        return views.ledger_view(row)


class Holds(History):
    status: Literal["held", "settled", "released"] | None = None
    request_id: str | None = Field(None, max_length=64, pattern="^[A-Za-z0-9_-]+$")


@router.get("/holds")
async def holds(request: Request, cid: CID, params: Annotated[Holds, Query()]):
    h = BalanceHold
    query = params.window(
        select(h).where(h.customer_id == cid),
        h.created_at,
        params.status == "held" or params.request_id,
    )
    if params.status:
        query = query.where(h.status == params.status)
    if params.request_id:
        query = query.where(h.request_id == params.request_id)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query.order_by(h.created_at.desc(), h.request_id), params)
        return page(
            params,
            total,
            [
                dict(
                    request_id=r.request_id,
                    amount=yuan(r.amount_micro),
                    status=r.status,
                    created_at=utc(r.created_at),
                    closed_at=utc(r.closed_at) if r.closed_at else None,
                )
                for (r,) in rows
            ],
        )


def payments(request):
    if not request.app.state.proxy.settings.mock_payment_enabled:
        raise missing()
    if request.app.state.operating:
        return request.app.state.operating.current(request.state.enterprise_actor.tenant_id)
    return request.app.state.payments


class Orders(History):
    status: Literal["pending", "paid", "closed"] | None = None
    order_id: UUID | None = None


@router.get("/orders")
async def orders(request: Request, cid: CID, params: Annotated[Orders, Query()]):
    payments(request)
    o = TopupOrder
    query = params.window(views.order_query(cid), o.created_at, params.order_id)
    if params.status:
        query = query.where(o.status == params.status)
    if params.order_id:
        query = query.where(o.id == params.order_id)
    async with request.app.state.sessions() as db:
        total, rows = await fetch(db, query, params)
        return page(params, total, [views.order_view(r) for r in rows])


@router.get("/orders/{order_id}")
async def order_detail(request: Request, cid: CID, order_id: UUID):
    payments(request)
    async with request.app.state.sessions() as db:
        row = (
            await db.execute(views.order_query(cid).where(TopupOrder.id == order_id))
        ).one_or_none()
        if not row:
            raise missing()
        return views.order_view(row)


class Order(Confirmation):
    amount: str = Field(max_length=16, pattern=r"^[0-9]+(\.[0-9]{1,2})?$")


@router.post("/orders")
async def create_order(request: Request, cid: CID, body: Order):
    service = payments(request)
    amount = _amount_micro(body.amount)
    # Domain separation: an external API idempotency header cannot match this digest.
    digest = hashlib.sha256(b"console\x00" + _token(request).encode()).hexdigest()
    async with transaction(request, cid) as (db, ops):
        existing = await db.scalar(
            select(TopupOrder).where(
                TopupOrder.customer_id == cid, TopupOrder.idempotency_key == digest
            )
        )
        if existing:
            if existing.amount_micro != amount:
                raise conflict("提交标识已用于其他金额")
            return dict(id=existing.id, replayed=True)
        order = await service.create_in_session(
            db, cid, None, amount, digest, str(ops.actor.id), source="web"
        )
        return dict(id=order.id, replayed=False)


@router.post("/orders/{order_id}/checkout")
async def checkout(request: Request, cid: CID, order_id: UUID, body: Confirmation):
    payments(request)
    async with transaction(request, cid) as (db, ops):
        order = await db.scalar(
            select(TopupOrder).where(
                TopupOrder.id == order_id,
                TopupOrder.customer_id == cid,
                TopupOrder.channel == "mock",
            )
        )
        if not order:
            raise missing()
        if order.status != "pending" or utc(order.expires_at) <= utcnow():
            raise conflict("订单不可支付")
        return dict(payment_url=payment_url(request.app.state.proxy.settings, order))
