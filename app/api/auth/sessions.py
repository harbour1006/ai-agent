"""Browser credentials are independent of virtual API keys."""

import hashlib
import re
import secrets
from datetime import timedelta
from uuid import UUID

from fastapi import Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tenancy
from app.core.errors import GatewayError
from app.db.models import CUSTOMER_ACTIVE, Customer, User, UserSession, utcnow

SESSION = "web_session"
CSRF = "web_csrf"
IDLE = timedelta(minutes=30)
LIFETIME = timedelta(hours=12)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def set_cookie(request: Request, response: Response, name: str, token: str | None) -> None:
    response.set_cookie(
        name,
        token or "",
        path="/api",
        secure=request.app.state.web_origin.startswith("https://"),
        httponly=True,
        samesite="strict",
        max_age=None if token else 0,
    )


def csrf_token(request: Request, response: Response) -> str:
    value = request.cookies.get(CSRF, "")
    if not _TOKEN.fullmatch(value):
        value = secrets.token_urlsafe(32)
        set_cookie(request, response, CSRF, value)
    return value


def require_csrf(request: Request) -> None:
    token = request.cookies.get(CSRF, "")
    headers = request.headers.getlist("x-csrf-token")
    if (
        request.headers.getlist("origin") != [request.app.state.web_origin]
        or not _TOKEN.fullmatch(token)
        or len(headers) != 1
        or not _TOKEN.fullmatch(headers[0])
        or not secrets.compare_digest(token, headers[0])
    ):
        raise GatewayError(403, "请求来源或安全令牌无效", "permission_error", "csrf_failed")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_hash(request: Request) -> str | None:
    token = request.cookies.get(SESSION, "")
    return digest(token) if _TOKEN.fullmatch(token) else None


async def active_user(
    db: AsyncSession, user_id: UUID, customer_id: UUID | None
) -> tuple[User | None, str | None]:
    # Same lock order as customer disablement: customer -> user -> sessions.
    allowed, business, models = await tenancy.check_identity(db, user_id)
    if not allowed:
        return None, None
    customer_name = None
    if customer_id is not None:
        customer = await db.get(Customer, customer_id, with_for_update={"read": True})
        if customer is None or customer.status != CUSTOMER_ACTIVE:
            return None, None
        customer_name = customer.name
    user = await db.get(User, user_id, with_for_update=True)
    if user is None or user.status != "active" or user.customer_id != customer_id:
        return None, None
    if customer_id and customer.tenant_id != user.tenant_id:
        return None, None
    exercise = db.info.get("exercise")
    user.directory_open = bool(
        exercise
        and user.tenant_id in exercise.owners
        and (not customer_id or exercise.permits(user.tenant_id, customer_id))
    )
    operating = db.info.get("operating")
    user.funds_open = bool(
        operating and user.tenant_id in operating.scopes and (business or models is not None)
    )
    user.reports_open = bool(
        operating and operating.reports and (user.funds_open or user.role == "platform_admin")
    )
    user.business_open = business
    user.rehearsal_models = models
    user.enterprise_open = business or models is not None
    tenancy.audit_scope(db, user)
    return user, customer_name


def unauthorized() -> GatewayError:
    return GatewayError(401, "请重新登录", "authentication_error", "session_invalid")


# Exact route templates, not prefixes: adding a new child never grants access.
ENTERPRISE = {
    "/api/admin/customer-options",
    "/api/admin/customers",
    "/api/admin/customers/{customer_id}",
    "/api/admin/customers/{customer_id}/disable",
    "/api/admin/customers/{customer_id}/enable",
    "/api/admin/customers/{customer_id}/access-policy",
    "/api/admin/model-options",
    "/api/admin/api-keys",
    "/api/admin/api-keys/{key_id}",
    "/api/admin/api-keys/{key_id}/revoke",
}
CONSOLE = {
    "/api/console/workspace",
    "/api/console/key-summary",
    "/api/console/api-keys",
    "/api/console/api-keys/{key_id}",
    "/api/console/api-keys/{key_id}/revoke",
}


FUNDS = {
    f"/api/admin/{suffix}"
    for suffix in (
        "funds",
        "funds/{customer_id}",
        "funds/preview",
        "funds/commit",
        "ledger",
        "ledger/{entry_id}",
        "holds",
        "orders",
        "orders/{order_id}",
        "payment-callbacks",
    )
} | {
    f"/api/console/{suffix}"
    for suffix in (
        "balance",
        "ledger",
        "ledger/{entry_id}",
        "holds",
        "orders",
        "orders/{order_id}",
        "orders/{order_id}/checkout",
    )
}
REPORTS = {
    f"/api/admin/{suffix}"
    for suffix in (
        "overview",
        "usage",
        "usage/{usage_id}",
        "reports/operations",
        "audit",
        "customers/{customer_id}/usage",
        "api-keys/{key_id}/usage",
        "reconciliation/runs",
        "reconciliation/runs/{run_id}",
        "reconciliation/upload",
        "reconciliation/findings/{finding_id}/review",
        "upstream-balances",
    )
} | {f"/api/console/{suffix}" for suffix in ("overview", "usage", "usage/{usage_id}", "guide")}


async def authenticated(request: Request, db: AsyncSession) -> tuple[User, UserSession, str | None]:
    hashed = session_hash(request)
    if not hashed:
        raise unauthorized()
    row = (
        await db.execute(
            select(User.id, User.customer_id)
            .join(UserSession)
            .where(UserSession.token_hash == hashed, UserSession.revoked_at.is_(None))
        )
    ).one_or_none()
    if row is None:
        raise unauthorized()
    user, name = await active_user(db, row.id, row.customer_id)
    if user is None:
        raise unauthorized()
    now = utcnow()
    session = await db.scalar(
        select(UserSession)
        .where(
            UserSession.token_hash == hashed,
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.last_active_at > now - IDLE,
            UserSession.expires_at > now,
        )
        .with_for_update()
    )
    if session is None:
        raise unauthorized()
    user.session_id = session.id
    if user.funds_open:
        tenancy.operating_owner.set(user.tenant_id)
    user.procurement_open = bool(
        getattr(request.app.state, "procurement", None)
        and user.role in ("super_admin", "platform_admin")
    )
    # Non-legacy identities may only use exact identity or enterprise routes.
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    if db.info.get("operating"):
        if path == "/api/console/exercise-account":
            raise GatewayError(403, "未开放", "permission_error", "forbidden")
        if user.funds_open and (path in FUNDS or (user.reports_open and path in REPORTS)):
            if (
                path.startswith("/api/admin/") and user.role not in tenancy.STAFF
            ) or "tenant_id" in request.query_params:
                raise GatewayError(403, "无权访问", "permission_error", "forbidden")
            session.last_active_at = now
            return user, session, name
        if path in REPORTS or path in FUNDS:
            raise GatewayError(403, "未开放", "permission_error", "forbidden")
    if path.startswith(("/api/admin/", "/api/console/")) and "tenant_id" in request.query_params:
        raise GatewayError(400, "不接受身份覆盖参数", "invalid_request_error", "invalid_request")
    if (
        path.startswith("/api/console/")
        and not user.business_open
        and path not in CONSOLE
        and not (
            user.directory_open and path in ("/api/console/models", "/api/console/exercise-account")
        )
    ):
        raise GatewayError(403, "无权访问", "permission_error", "forbidden")
    if path.startswith("/api/admin/"):
        identity = path in {
            "/api/admin/workspace",
            "/api/admin/users",
            "/api/admin/invitations",
            "/api/admin/invitations/{link_id}/revoke",
            "/api/admin/users/{user_id}/reset-link",
            "/api/admin/users/{user_id}/disable",
            "/api/admin/users/{user_id}/enable",
        }
        if user.role not in tenancy.STAFF or (
            not identity
            and not (user.directory_open and path == "/api/admin/catalog")
            and not (user.procurement_open and path == "/api/admin/procurement")
            and not user.business_open
            and not (user.enterprise_open and path in ENTERPRISE)
        ):
            raise GatewayError(403, "无权访问", "permission_error", "forbidden")
    session.last_active_at = now
    return user, session, name


async def current_user(request: Request) -> User:
    async with request.app.state.sessions.begin() as db:
        user, _, _ = await authenticated(request, db)
        return user
