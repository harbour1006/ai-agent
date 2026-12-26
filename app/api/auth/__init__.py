"""Session-based browser authentication and workspace access."""

import secrets
from datetime import UTC

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from app.core.audit import record_audit
from app.core.errors import GatewayError
from app.core.invitations import lock_admin
from app.core.login_limiter import LoginLimiter
from app.core.passwords import hash_password, normalize, verify_password
from app.db.models import User, UserSession, utcnow

from .sessions import (
    LIFETIME,
    SESSION,
    active_user,
    authenticated,
    csrf_token,
    current_user,
    digest,
    require_csrf,
    session_hash,
    set_cookie,
    unauthorized,
)

__all__ = ["router", "current_user", "require_csrf"]
router = APIRouter(prefix="/api")


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(max_length=512)
    password: str = Field(repr=False)


class ChangePassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(repr=False)
    new_password: str = Field(repr=False)


def _identity(user: User, name: str | None) -> dict:
    return {
        "id": user.id,
        "tenant_id": user.tenant_id,
        "business_open": user.business_open,
        **(dict(funds_open=True, reports_open=user.reports_open) if user.funds_open else {}),
        **(dict(reports_open=True) if user.role == "platform_admin" and user.reports_open else {}),
        "directory_open": user.directory_open,
        "enterprise_open": user.enterprise_open,
        "procurement_open": getattr(user, "procurement_open", False),
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "customer_id": user.customer_id,
        "customer_name": name,
        "permissions": ["manage_users"]
        if user.role == "super_admin" or (user.role == "operator" and user.enterprise_open)
        else [],
        "last_login_at": user.last_login_at.replace(tzinfo=UTC) if user.last_login_at else None,
        "status": user.status,
    }


@router.get("/auth/csrf")
async def csrf(request: Request, response: Response) -> dict:
    return {"csrf_token": csrf_token(request, response)}


async def _login(request: Request, response: Response, account: str, password: str) -> dict | None:
    sessions = request.app.state.sessions
    column = User.email_normalized if "@" in account else User.username_normalized
    async with sessions() as db:
        row = (
            (
                await db.execute(
                    select(User.id, User.customer_id, User.password_hash).where(column == account)
                )
            ).one_or_none()
            if account.isprintable()
            else None
        )
    # Don't hold a connection or lock while doing Argon2 work. Recheck under lock afterwards.
    valid = await verify_password(password, row.password_hash if row else None)
    async with sessions.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            await lock_admin(db)
        user, name = (
            await active_user(db, row.id, row.customer_id) if valid and row else (None, None)
        )
        if user is None or user.password_hash != row.password_hash:
            db.info["identity_scope"] = "anonymous"
            record_audit(db, "web.anonymous", "user.login", "user", "unknown", result="failure")
            return None
        now = utcnow()
        previous = session_hash(request)
        if previous:
            await db.execute(
                update(UserSession)
                .where(UserSession.token_hash == previous, UserSession.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason="replaced")
            )
        token = secrets.token_urlsafe(32)
        user.last_login_at = now
        db.add(
            UserSession(
                user_id=user.id,
                token_hash=digest(token),
                created_at=now,
                last_active_at=now,
                expires_at=now + LIFETIME,
            )
        )
        user.procurement_open = bool(
            getattr(request.app.state, "procurement", None)
            and user.role in ("super_admin", "platform_admin")
        )
        record_audit(db, f"web.{user.id}", "user.login", "user", user.id)
    set_cookie(request, response, SESSION, token)
    return _identity(user, name)


@router.post("/auth/login", dependencies=[Depends(require_csrf)])
async def login(request: Request, response: Response, data: Login) -> dict:
    limiter: LoginLimiter = request.app.state.login_limiter
    source = request.client.host if request.client else "unknown"
    account = normalize(data.login)
    retry = limiter.reserve(source, account)
    if retry:
        raise GatewayError(
            429,
            "尝试次数过多，请稍后重试",
            "rate_limit_error",
            "login_rate_limited",
            {"Retry-After": str(retry)},
        )
    failed = False
    try:
        identity = await _login(request, response, account, data.password)
        if identity is None:
            failed = True
            raise GatewayError(
                401, "账号或密码错误，或账号不可用", "authentication_error", "invalid_credentials"
            )
        return identity
    finally:
        limiter.finish(source, account, failed=failed)


async def _workspace(request: Request, *, customer: bool | None = None) -> dict:
    async with request.app.state.sessions.begin() as db:
        user, _, name = await authenticated(request, db)
        if (customer is True and user.role != "customer") or (
            customer is False and user.role not in ("super_admin", "operator", "finance")
        ):
            raise GatewayError(403, "无权访问", "permission_error", "forbidden")
        return _identity(user, name)


@router.get("/auth/me")
async def me(request: Request) -> dict:
    return await _workspace(request)


@router.get("/admin/workspace")
async def admin_workspace(request: Request) -> dict:
    return await _workspace(request, customer=False)


@router.get("/console/workspace")
async def console_workspace(request: Request) -> dict:
    return await _workspace(request, customer=True)


@router.post("/auth/logout", dependencies=[Depends(require_csrf)])
async def logout(request: Request, response: Response) -> dict:
    async with request.app.state.sessions.begin() as db:
        user, session, _ = await authenticated(request, db)
        session.revoked_at = utcnow()
        session.revoke_reason = "logout"
        record_audit(db, f"web.{user.id}", "user.logout", "user", user.id)
    set_cookie(request, response, SESSION, None)
    return {"ok": True}


@router.post("/auth/change-password", dependencies=[Depends(require_csrf)])
async def change_password(request: Request, response: Response, data: ChangePassword) -> dict:
    original = await current_user(request)
    if not await verify_password(data.current_password, original.password_hash):
        raise GatewayError(400, "原密码错误", "invalid_request_error", "incorrect_password")
    try:
        encoded = await hash_password(data.new_password)
    except ValueError:
        raise GatewayError(
            400, "密码应为 12 至 128 个字符", "invalid_request_error", "invalid_password"
        ) from None
    async with request.app.state.sessions.begin() as db:
        user, _, _ = await authenticated(request, db)
        if user.id != original.id or user.password_hash != original.password_hash:
            raise unauthorized()
        now = utcnow()
        user.password_hash = encoded
        user.password_changed_at = now
        await db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=now, revoke_reason="password_changed")
        )
        record_audit(db, f"web.{user.id}", "user.change_password", "user", user.id)
    set_cookie(request, response, SESSION, None)
    return {"ok": True}
