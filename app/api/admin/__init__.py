"""8A account administration and unauthenticated one-time link redemption."""

from contextlib import asynccontextmanager, suppress
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import current_user, require_csrf
from app.api.auth.sessions import authenticated
from app.core import audit, invitations
from app.core.errors import GatewayError
from app.core.passwords import normalize, validate_identity
from app.db.models import Customer, User, UserInvitation, utcnow


async def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api", dependencies=[Depends(no_store)])


def forbidden() -> GatewayError:
    return GatewayError(403, "无权执行此操作", "permission_error", "forbidden")


def missing() -> GatewayError:
    return GatewayError(404, "对象不存在", "invalid_request_error", "not_found")


def check_manager(actor: User) -> None:
    if not actor.tenant_id or (
        actor.role != "super_admin" and not (actor.role == "operator" and actor.business_open)
    ):
        raise forbidden()


async def manager(request: Request) -> User:
    actor = await current_user(request)
    check_manager(actor)
    return actor


@asynccontextmanager
async def write(request: Request):
    require_csrf(request)
    async with request.app.state.sessions.begin() as db:
        await invitations.lock_admin(db)
        actor, _, _ = await authenticated(request, db)
        check_manager(actor)
        yield db, actor


class Filters(BaseModel):
    page: int = Field(default=1, ge=1, le=1000000)
    page_size: int = Field(default=20, ge=1, le=100)
    q: str = Field(default="", max_length=254)
    role: str = ""
    status: str = ""

    def scope(self, query, actor: User, status):
        query = query.where(User.tenant_id == actor.tenant_id)
        if actor.role == "operator":
            query = query.where(User.role == "customer")
        if self.role:
            query = query.where(User.role == self.role)
        if self.status:
            query = query.where(status == self.status)
        if self.q:
            value = normalize(self.q)
            query = query.where(
                or_(
                    User.username_normalized.contains(value, autoescape=True),
                    User.email_normalized.contains(value, autoescape=True),
                    User.display_name.icontains(self.q, autoescape=True),
                )
            )
        return query

    async def fetch(self, request: Request, query):
        async with request.app.state.sessions() as db:
            total = await db.scalar(
                select(func.count()).select_from(query.order_by(None).subquery())
            )
            rows = await db.execute(
                query.offset((self.page - 1) * self.page_size).limit(self.page_size)
            )
            return {"total": total, "items": [dict(row) for row in rows.mappings()]}


Manager = Annotated[User, Depends(manager)]
Params = Annotated[Filters, Query()]


@router.get("/admin/customer-options")
async def customer_options(request: Request, actor: Manager, params: Params):
    if not actor.business_open:
        raise forbidden()
    query = select(Customer.id, Customer.name).where(
        Customer.status == "active", Customer.tenant_id == actor.tenant_id
    )
    if params.q:
        match = Customer.name.icontains(params.q, autoescape=True)
        with suppress(ValueError):
            match = or_(match, Customer.id == UUID(params.q.strip()))
        query = query.where(match)
    return await params.fetch(request, query.order_by(Customer.name, Customer.id))


@router.get("/admin/users")
async def users(request: Request, actor: Manager, params: Params):
    query = select(
        User.id,
        User.username,
        User.email,
        User.display_name,
        User.role,
        User.status,
        User.customer_id,
        Customer.name.label("customer_name"),
        User.last_login_at,
    ).outerjoin(
        Customer, (Customer.id == User.customer_id) & (Customer.tenant_id == User.tenant_id)
    )
    query = params.scope(query, actor, User.status)
    return await params.fetch(request, query.order_by(User.created_at.desc(), User.id))


@router.get("/admin/invitations")
async def links(request: Request, actor: Manager, params: Params):
    status = case(
        (UserInvitation.used_at.is_not(None), "used"),
        (UserInvitation.revoked_at.is_not(None), "revoked"),
        (UserInvitation.expires_at <= utcnow(), "expired"),
        else_="pending",
    )
    query = select(
        UserInvitation.id,
        UserInvitation.user_id,
        User.username,
        UserInvitation.purpose,
        status.label("status"),
        UserInvitation.created_at,
        UserInvitation.expires_at,
    ).join(User, User.id == UserInvitation.user_id)
    query = params.scope(query, actor, status)
    return await params.fetch(
        request, query.order_by(UserInvitation.created_at.desc(), UserInvitation.id)
    )


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    username: str = Field(max_length=128)
    email: str = Field(max_length=512)
    display_name: str = Field(min_length=1, max_length=100)
    role: Literal["customer", "super_admin", "operator", "finance"]
    customer_id: UUID | None = None


class Reissue(BaseModel, extra="forbid"):
    user_id: UUID


async def create_user(db: AsyncSession, actor: User, body: NewUser) -> User:
    if actor.role == "operator" and body.role != "customer":
        raise forbidden()
    try:
        validate_identity(body.username, body.email)
        if (body.role == "customer") != (
            body.customer_id is not None
        ) or not body.display_name.isprintable():
            raise ValueError
    except ValueError:
        raise GatewayError(
            400, "账号信息无效", "invalid_request_error", "invalid_identity"
        ) from None
    if body.customer_id and not actor.business_open:
        raise forbidden()
    if body.customer_id and not await invitations.active_customer(
        db, body.customer_id, actor.tenant_id
    ):
        raise missing()
    user = User(
        tenant_id=actor.tenant_id,
        **body.model_dump(),
        status="invited",
        username_normalized=normalize(body.username),
        email_normalized=normalize(body.email),
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        raise GatewayError(
            409, "用户名或邮箱已存在", "invalid_request_error", "identity_exists"
        ) from None
    return user


async def managed_user(db: AsyncSession, actor: User, user_id: UUID) -> User:
    query = select(User).where(User.id == user_id, User.tenant_id == actor.tenant_id)
    if actor.role == "operator":
        query = query.where(User.role == "customer")
    row = (await db.execute(query.with_only_columns(User.customer_id))).one_or_none()
    if not row or (
        row.customer_id
        and (
            not actor.business_open
            or not await invitations.active_customer(db, row.customer_id, actor.tenant_id)
        )
    ):
        raise missing()
    target = await db.scalar(query.with_for_update())
    if not target:
        raise missing()
    if actor.id == target.id:
        raise forbidden()
    # The locked, active actor must itself be a super admin for any admin target.
    return target


@router.post("/admin/invitations")
async def invite(request: Request, body: NewUser | Reissue):
    async with write(request) as (db, actor):
        if isinstance(body, Reissue):
            target = await managed_user(db, actor, body.user_id)
        else:
            target = await create_user(db, actor, body)
        purpose = "reset" if target.status == "reset_required" else "activate"
        path = await invitations.issue(db, actor, target, purpose)
        return {"link": request.app.state.web_origin + path}


@router.post("/admin/invitations/{link_id}/revoke")
async def revoke(request: Request, link_id: UUID):
    async with write(request) as (db, actor):
        user_id = await db.scalar(
            select(UserInvitation.user_id)
            .join(User, User.id == UserInvitation.user_id)
            .where(UserInvitation.id == link_id, User.tenant_id == actor.tenant_id)
        )
        if not user_id:
            raise missing()
        await managed_user(db, actor, user_id)
        link = await db.get(UserInvitation, link_id, with_for_update=True)
        if link.used_at or link.revoked_at:
            raise invitations.conflict()
        link.revoked_at = utcnow()
        audit.record_audit(db, str(actor.id), "invitation.revoke", "invitation", link.id)
    return {"ok": True}


@router.post("/admin/users/{user_id}/reset-link")
async def reset_link(request: Request, user_id: UUID):
    async with write(request) as (db, actor):
        target = await managed_user(db, actor, user_id)
        path = await invitations.issue(db, actor, target, "reset")
        return {"link": request.app.state.web_origin + path}


@router.post("/admin/users/{user_id}/disable")
async def disable(request: Request, user_id: UUID):
    async with write(request) as (db, actor):
        target = await managed_user(db, actor, user_id)
        if target.status == "disabled":
            raise invitations.conflict()
        target.status = "disabled"
        target.password_hash = None
        await invitations.revoke_sessions(db, user_id, "user_disabled")
        await invitations.revoke_links(db, user_id)
        audit.record_audit(db, str(actor.id), "user.disable", "user", user_id)
    return {"ok": True}


@router.post("/admin/users/{user_id}/enable")
async def enable(request: Request, user_id: UUID):
    async with write(request) as (db, actor):
        target = await managed_user(db, actor, user_id)
        if target.status != "disabled":
            raise invitations.conflict()
        target.password_hash = None
        target.status = "reset_required" if target.password_changed_at else "invited"
        audit.record_audit(db, str(actor.id), "user.enable", "user", user_id)
    return {"ok": True}


class Redemption(BaseModel, extra="forbid"):
    token: str = Field(max_length=256, repr=False)
    password: str = Field(repr=False)


class Activation(Redemption):
    activation_code: str | None = Field(default=None, max_length=128, repr=False)


@router.post("/auth/activate")
async def activate(request: Request, body: Activation):
    require_csrf(request)
    await invitations.consume(
        request.app.state.sessions, body.token, body.password, "activate", body.activation_code
    )
    return {"ok": True}


@router.post("/auth/reset-password")
async def reset_password(request: Request, body: Redemption):
    require_csrf(request)
    await invitations.consume(request.app.state.sessions, body.token, body.password, "reset")
    return {"ok": True}
