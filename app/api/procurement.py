"""Platform controls permission; only the owner controls subscriptions and bindings."""

from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import forbidden, missing, write
from app.api.admin.writes import NewCustomer, _token
from app.api.auth import current_user
from app.api.auth.sessions import digest
from app.api.platform import Revision, access, conflict
from app.core import audit, catalog
from app.core.admin_operations import _digest
from app.db.models import (
    AdminIdempotencyRecord,
    CredentialRef,
    PurchaseBinding,
    PurchasePermit,
    Tenant,
)

router = APIRouter()
ADMIN = "/api/admin/procurement"
PLATFORM = "/api/platform/tenants/{tid}/procurement"


class Change(Revision):
    action: str
    value: int | None = Field(default=None, gt=0, le=40)


def resolver(request):
    result = request.app.state.procurement
    if not result or request.query_params:
        raise forbidden()
    return result


async def view(db, service, tid, platform):
    p = await db.get(PurchasePermit, tid)
    if not p or (await db.get(Tenant, tid)).self_operated:
        return dict(approved=False, revision=0, enabled=False, ceiling=0)
    data = dict(
        approved=True,
        revision=p.revision,
        enabled=p.permitted,
        ceiling=min(p.ceiling, service.limit),
    )
    if platform:
        return data
    binding = await db.get(PurchaseBinding, tid)
    refs = (
        await db.scalars(
            select(CredentialRef)
            .where(CredentialRef.tenant_id == tid)
            .order_by(CredentialRef.version)
        )
    ).all()
    version = binding.version if binding else None
    ready = any(r.version == version and service.credential(p, r) for r in refs)
    data.update(
        alias=p.alias,
        enabled=p.enabled,
        permitted=p.permitted,
        capacity=service.capacity(p),
        bound=bool(binding),
        subscribed=p.subscribed,
        ready=ready and p.enabled and p.permitted and p.subscribed,
        model=catalog.FLASH,
        version=version,
        versions=[r.version for r in refs if r.version >= (version or 1)],
    )
    return data


@router.get(ADMIN)
async def directory(request: Request):
    actor = await current_user(request)
    if actor.role != "super_admin" or not actor.procurement_open:
        raise forbidden()
    async with request.app.state.sessions() as db:
        return await view(db, resolver(request), actor.tenant_id, False)


@router.get(PLATFORM)
async def permit(request: Request, tid: UUID):
    async with access(request) as (db, actor):
        if not await db.get(Tenant, tid):
            raise missing()
        return await view(db, resolver(request), tid, True)


async def apply(db, service, p, cmd, platform):
    action = cmd.action
    allowed = (
        {"pause", "resume", "ceiling"}
        if platform
        else {"bind", "rotate", "subscribe", "unsubscribe", "enable", "disable", "capacity"}
    )
    if action not in allowed:
        raise forbidden()
    if (action in {"bind", "rotate", "ceiling", "capacity"}) != (cmd.value is not None):
        raise conflict()
    if not platform and not p.permitted:
        raise conflict()
    binding = await db.get(PurchaseBinding, p.tenant_id)
    if action in ("bind", "rotate"):
        if bool(binding) != (action == "rotate") or (binding and binding.version >= cmd.value):
            raise conflict()
        ref = await db.get(CredentialRef, (p.tenant_id, cmd.value))
        if not ref:
            raise missing()
        if not service.credential(p, ref):
            raise conflict()
        if binding:
            binding.version = cmd.value
        else:
            db.add(PurchaseBinding(tenant_id=p.tenant_id, version=cmd.value))
    elif action in ("ceiling", "capacity"):
        if cmd.value > min(p.ceiling, service.limit) or cmd.value == getattr(p, action):
            raise conflict()
        setattr(p, action, cmd.value)
    else:
        attr = {
            "pause": "permitted",
            "resume": "permitted",
            "subscribe": "subscribed",
            "unsubscribe": "subscribed",
            "enable": "enabled",
            "disable": "enabled",
        }[action]
        desired = action in ("resume", "subscribe", "enable")
        if getattr(p, attr) == desired:
            raise conflict()
        if action in ("subscribe", "enable") and (
            not binding
            or not service.credential(
                p, await db.get(CredentialRef, (p.tenant_id, binding.version))
            )
        ):
            raise conflict()
        if action == "enable" and not p.subscribed:
            raise conflict()
        if action == "unsubscribe":
            p.enabled = False
        setattr(p, attr, desired)
    p.revision += 1
    if action not in ("capacity", "ceiling"):
        p.generation += 1


async def change(request, cmd, tid=None):
    service = resolver(request)
    platform = tid is not None
    try:
        NewCustomer.safe_name(cmd.reason)
        async with access(request, write=True) if platform else write(request) as (db, actor):
            if not platform:
                if actor.role != "super_admin" or not actor.procurement_open:
                    raise forbidden()
                tid = actor.tenant_id
            p = await db.get(PurchasePermit, tid, with_for_update=True)
            if not p or (await db.get(Tenant, tid)).self_operated:
                raise missing()
            key = (actor.id, "purchase.change", digest(_token(request)))
            payload = _digest(dict(target=str(tid), **cmd.model_dump()))
            old = await db.get(AdminIdempotencyRecord, key)
            if old:
                if old.payload_digest != payload or old.resource_id != tid:
                    raise conflict()
                return dict(ok=True, replayed=True)
            if p.revision != cmd.revision:
                raise conflict()
            await apply(db, service, p, cmd, platform)
            db.add(
                AdminIdempotencyRecord(
                    actor_id=actor.id,
                    action=key[1],
                    idempotency_digest=key[2],
                    payload_digest=payload,
                    resource_id=tid,
                )
            )
            audit.record_audit(
                db,
                str(actor.id),
                "purchase." + cmd.action,
                "tenant",
                tid,
                {"reason": cmd.reason, "revision": p.revision, "source": "web"},
            )
        request.app.state.proxy.gate.configure(service.pool(p), service.capacity(p), p.revision)
        return dict(ok=True, replayed=False)
    except ValueError:
        raise conflict() from None
    except (RuntimeError, SQLAlchemyError):
        raise catalog.unavailable() from None


@router.post(ADMIN)
async def manage(request: Request, cmd: Change):
    return await change(request, cmd)


@router.post(PLATFORM)
async def control(request: Request, tid: UUID, cmd: Change):
    return await change(request, cmd, tid)
