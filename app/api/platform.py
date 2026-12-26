"""Platform commands operate on tenants, never as a tenant member."""

from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.admin import forbidden, missing
from app.api.admin.writes import _token
from app.api.auth.sessions import authenticated, digest, require_csrf
from app.core import audit, invitations
from app.core.admin_operations import _digest
from app.core.errors import GatewayError
from app.core.passwords import normalize, validate_identity
from app.db.models import AdminIdempotencyRecord, Tenant, User, UserInvitation, UserSession, utcnow

router = APIRouter(prefix="/api/platform")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def explicit_confirmation(cls, v):
        if not v:
            raise ValueError
        return v

    reason: str = Field(min_length=1, max_length=160)

    @field_validator("*")
    @classmethod
    def safe(cls, v):
        if isinstance(v, str) and not v.isprintable():
            raise ValueError
        return v


class Create(Command):
    code: str = Field(pattern=r"^[a-z0-9-]{3,48}$")
    name: str = Field(min_length=1, max_length=100)
    self_operated: bool = False


class Revision(Command):
    revision: int = Field(gt=0)


class Rename(Revision):
    name: str = Field(min_length=1, max_length=100)


class Invite(Revision):
    username: str = Field(min_length=1, max_length=128)
    email: str = Field(min_length=1, max_length=512)
    display_name: str = Field(min_length=1, max_length=100)
    resend: bool = False


def view(t):
    return dict(
        id=t.id,
        code=t.code,
        name=t.name,
        status=t.status,
        self_operated=t.self_operated,
        revision=t.revision,
        first_admin="active" if t.onboarded else "pending" if t.first_admin_id else "none",
    )


def conflict():
    return GatewayError(
        409, "标识不可用或状态已变化，请刷新核对", "invalid_request_error", "tenant_conflict"
    )


@asynccontextmanager
async def access(request, *, write=False):
    if write:
        require_csrf(request)
    try:
        async with request.app.state.sessions.begin() as db:
            if write:
                await invitations.lock_admin(db)
            actor, _, _ = await authenticated(request, db)
            if actor.role != "platform_admin" or actor.tenant_id or actor.customer_id:
                raise forbidden()
            yield db, actor
    except IntegrityError:
        raise conflict() from None
    except SQLAlchemyError:
        raise GatewayError(
            503, "平台暂不可用，请核对原操作结果", "server_error", "platform_unavailable"
        ) from None


@router.get("/workspace")
async def workspace(request: Request):
    async with access(request) as (db, actor):
        counts = dict(
            (await db.execute(select(Tenant.status, func.count()).group_by(Tenant.status))).all()
        )
        totals = {}
        if actor.reports_open:
            if request.query_params:
                raise forbidden()
            from app.db.models import Customer, OperatingScope, UsageRecord

            n, tokens = (
                await db.execute(
                    select(
                        func.count(UsageRecord.id),
                        func.sum(UsageRecord.prompt_tokens + UsageRecord.completion_tokens),
                    )
                    .select_from(UsageRecord)
                    .join(Customer, Customer.id == UsageRecord.customer_id)
                    .join(OperatingScope, OperatingScope.tenant_id == Customer.tenant_id)
                )
            ).one()
            totals = dict(requests=n, tokens=int(tokens or 0))
        return dict(
            **totals,
            id=actor.id,
            total=sum(counts.values()),
            active=counts.get("active", 0),
            disabled=counts.get("disabled", 0),
        )


@router.get("/tenants")
async def listing(
    request: Request,
    q: str = Query("", max_length=100),
    status: Literal["active", "disabled"] | None = None,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
):
    async with access(request) as (db, _):
        query = select(Tenant)
        if q:
            query = query.where(
                or_(
                    Tenant.name.icontains(q, autoescape=True),
                    Tenant.code.icontains(q, autoescape=True),
                )
            )
        if status:
            query = query.where(Tenant.status == status)
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        rows = await db.scalars(
            query.order_by(Tenant.created_at.desc(), Tenant.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return dict(total=total, items=[view(t) for t in rows])


@router.get("/tenants/{tid}")
async def detail(request: Request, tid: UUID):
    async with access(request) as (db, _):
        tenant = await db.get(Tenant, tid)
        if not tenant:
            raise missing()
        users = select(User.id).where(User.tenant_id == tid)
        sessions = select(func.count(UserSession.id)).where(
            UserSession.user_id.in_(users), UserSession.revoked_at.is_(None)
        )
        links = select(func.count(UserInvitation.id)).where(
            UserInvitation.user_id.in_(users),
            UserInvitation.used_at.is_(None),
            UserInvitation.revoked_at.is_(None),
        )
        return view(tenant) | dict(
            accounts=await db.scalar(select(func.count()).select_from(users.subquery())),
            sessions=await db.scalar(sessions),
            links=await db.scalar(links),
        )


async def first_invite(db, actor, t, body):
    if t.status != "active" or t.onboarded or bool(t.first_admin_id) != body.resend:
        raise conflict()
    if await db.scalar(
        select(User.id)
        .where(User.tenant_id == t.id, User.role == "super_admin", User.status == "active")
        .limit(1)
    ):
        raise conflict()
    try:
        validate_identity(body.username, body.email)
    except ValueError:
        raise conflict() from None
    name, email = normalize(body.username), normalize(body.email)
    if body.resend:
        user = await db.scalar(
            select(User)
            .where(
                User.id == t.first_admin_id,
                User.tenant_id == t.id,
                User.role == "super_admin",
                User.status == "invited",
            )
            .with_for_update()
        )
        if not user or (user.username_normalized, user.email_normalized, user.display_name) != (
            name,
            email,
            body.display_name,
        ):
            raise conflict()
    else:
        user = User(
            tenant_id=t.id,
            role="super_admin",
            status="invited",
            username=body.username,
            username_normalized=name,
            email=body.email,
            email_normalized=email,
            display_name=body.display_name,
        )
        db.add(user)
        await db.flush()
        t.first_admin_id = user.id
    return await invitations.issue(db, actor, user, "activate")


async def execute(request, action, body, tid=None):
    async with access(request, write=True) as (db, actor):
        token = digest(_token(request))
        payload = _digest({"tenant": str(tid), "action": action, **body.model_dump()})
        key = (actor.id, action, token)
        record = await db.get(AdminIdempotencyRecord, key)
        if record:
            if record.payload_digest != payload:
                raise conflict()
            return {"id": record.resource_id, "replayed": True}
        extra = {}
        if isinstance(body, Create):
            t = Tenant(code=body.code, name=body.name, self_operated=body.self_operated)
            db.add(t)
            await db.flush()
        else:
            t = await db.get(Tenant, tid, with_for_update=True)
            if not t:
                raise missing()
            if t.revision != body.revision:
                raise conflict()
            if isinstance(body, Rename):
                t.name = body.name
            elif isinstance(body, Invite):
                if body.resend:
                    path = await first_invite(db, actor, t, body)
                else:
                    async with invitations.new_identity(request, db, actor):
                        path = await first_invite(db, actor, t, body)
                extra["link"] = request.app.state.web_origin + path
            else:
                desired = "active" if action == "tenant.enable" else "disabled"
                if t.status == desired:
                    raise conflict()
                t.status = desired
                if desired == "disabled":
                    ids = select(User.id).where(User.tenant_id == tid)
                    now = utcnow()
                    await db.execute(
                        update(UserSession)
                        .where(UserSession.user_id.in_(ids), UserSession.revoked_at.is_(None))
                        .values(revoked_at=now, revoke_reason="tenant_disabled")
                    )
                    await db.execute(
                        update(UserInvitation)
                        .where(
                            UserInvitation.user_id.in_(ids),
                            UserInvitation.revoked_at.is_(None),
                            UserInvitation.used_at.is_(None),
                        )
                        .values(revoked_at=now)
                    )
            t.revision += 1
        db.add(
            AdminIdempotencyRecord(
                actor_id=actor.id,
                action=action,
                idempotency_digest=token,
                payload_digest=payload,
                resource_id=t.id,
            )
        )
        audit.record_audit(
            db,
            str(actor.id),
            action,
            "tenant",
            t.id,
            {"source": "web", "revision": t.revision, "reason_digest": digest(body.reason)},
        )
        return view(t) | extra | {"replayed": False}


@router.post("/tenants")
async def create(request: Request, body: Create):
    return await execute(request, "tenant.create", body)


@router.patch("/tenants/{tid}")
async def rename(request: Request, tid: UUID, body: Rename):
    return await execute(request, "tenant.rename", body, tid)


@router.post("/tenants/{tid}/enable")
async def enable(request: Request, tid: UUID, body: Revision):
    return await execute(request, "tenant.enable", body, tid)


@router.post("/tenants/{tid}/disable")
async def disable(request: Request, tid: UUID, body: Revision):
    return await execute(request, "tenant.disable", body, tid)


@router.post("/tenants/{tid}/first-admin-invitations")
async def invite(request: Request, tid: UUID, body: Invite):
    return await execute(request, "tenant.first_admin", body, tid)
