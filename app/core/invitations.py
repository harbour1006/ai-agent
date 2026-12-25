"""One-time web credentials. All mutations and their audit records share a transaction."""

import hashlib
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import audit, tenancy
from app.core.errors import GatewayError
from app.core.passwords import hash_password
from app.db.models import Customer, Tenant, User, UserInvitation, UserSession, utcnow


def invalid_link() -> GatewayError:
    return GatewayError(
        400, "链接无效或已过期，请联系管理员", "invalid_request_error", "invalid_link"
    )


def conflict() -> GatewayError:
    return GatewayError(409, "账号或链接状态不允许此操作", "invalid_request_error", "invalid_state")


async def lock_admin(session: AsyncSession) -> None:
    # Serialize state transitions, including concurrent attempts to disable each other.
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))
    else:
        await session.execute(text("SELECT pg_advisory_xact_lock(80600)"))


async def active_customer(session: AsyncSession, customer_id: UUID, tenant_id: UUID) -> bool:
    # Also serialize against CLI customer disable, which updates this row first.
    return (
        await session.scalar(
            select(Customer.status)
            .where(Customer.id == customer_id, Customer.tenant_id == tenant_id)
            .with_for_update()
        )
        == "active"
    )


async def revoke_sessions(session: AsyncSession, user_id: UUID, reason: str) -> None:
    await session.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=utcnow(), revoke_reason=reason)
    )


async def revoke_links(session: AsyncSession, user_id: UUID) -> None:
    await session.execute(
        update(UserInvitation)
        .where(
            UserInvitation.user_id == user_id,
            UserInvitation.used_at.is_(None),
            UserInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=utcnow())
    )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def issue(session: AsyncSession, actor: User, target: User, purpose: str) -> str:
    first = actor.role == "platform_admin"
    if first:
        if target.role != "super_admin" or purpose != "activate" or not target.tenant_id:
            raise conflict()
        tenant = await session.get(Tenant, target.tenant_id, with_for_update=True)
        if (
            not tenant
            or tenant.status != "active"
            or tenant.onboarded
            or tenant.first_admin_id != target.id
        ):
            raise conflict()
    elif (
        not actor.tenant_id
        or actor.tenant_id != target.tenant_id
        or (
            actor.role != "super_admin"
            and not (actor.role == "operator" and target.role == "customer")
        )
    ):
        raise conflict()
    if purpose == "reset":
        if target.status not in ("active", "reset_required"):
            raise conflict()
        target.status = "reset_required"
        target.password_hash = None
        await revoke_sessions(session, target.id, "password_reset")
    elif target.status != "invited":
        raise conflict()
    await revoke_links(session, target.id)
    now = utcnow()
    token = secrets.token_urlsafe(32)
    link = UserInvitation(
        id=uuid4(),
        first_admin=first,
        user_id=target.id,
        purpose=purpose,
        token_hash=_digest(token),
        created_by=actor.id,
        created_at=now,
        expires_at=now + (timedelta(hours=24) if purpose == "activate" else timedelta(minutes=30)),
    )
    session.add(link)
    audit.record_audit(
        session,
        str(actor.id),
        "invitation.issue",
        "invitation",
        link.id,
        {
            "user_id": str(target.id),
            "purpose": purpose,
            "tenant_id": str(target.tenant_id),
            "source": "web",
        },
    )
    path = "activate" if purpose == "activate" else "reset-password"
    return f"/{path}#token={token}"


def _pending(token: str, purpose: str):
    return select(UserInvitation).where(
        UserInvitation.token_hash == _digest(token),
        UserInvitation.purpose == purpose,
        UserInvitation.used_at.is_(None),
        UserInvitation.revoked_at.is_(None),
        UserInvitation.expires_at > utcnow(),
    )


def valid_code(first: bool, digest: str | None, code: str | None) -> bool:
    if not first:
        return code is None and digest is None
    return bool(code and digest and secrets.compare_digest(_digest(code), digest))


async def consume(
    sessions: async_sessionmaker, token: str, password: str, purpose: str, code: str | None = None
) -> None:
    # Reject unknown tokens before Argon2; never hold a transaction during hashing.
    async with sessions() as session:
        subject = (
            await session.execute(
                _pending(token, purpose)
                .join(User, User.id == UserInvitation.user_id)
                .with_only_columns(
                    User.id,
                    User.customer_id,
                    User.tenant_id,
                    UserInvitation.first_admin,
                    UserInvitation.code_digest,
                )
            )
        ).one_or_none()
        if (
            subject is None
            or not subject.tenant_id
            or not valid_code(subject.first_admin, subject.code_digest, code)
        ):
            raise invalid_link()
    try:
        encoded = await hash_password(password)
    except ValueError:
        raise GatewayError(
            400, "密码应为 12～128 个字符", "invalid_request_error", "invalid_password"
        ) from None
    async with sessions.begin() as session:
        await lock_admin(session)
        tenant = await session.get(Tenant, subject.tenant_id, with_for_update=True)
        if not tenant or tenant.status != "active":
            raise invalid_link()
        if subject.customer_id and (
            (
                tenant.id != await tenancy.verified(session)
                and await tenancy.rehearsal(session, tenant) is None
            )
            or not await active_customer(session, subject.customer_id, tenant.id)
        ):
            raise invalid_link()
        user = await session.get(User, subject.id, with_for_update=True)
        expected = "invited" if purpose == "activate" else "reset_required"
        if not user or user.status != expected or user.customer_id != subject.customer_id:
            raise invalid_link()
        link = await session.scalar(_pending(token, purpose).with_for_update())
        if (
            not link
            or link.user_id != user.id
            or user.tenant_id != tenant.id
            or not valid_code(link.first_admin, link.code_digest, code)
        ):
            raise invalid_link()
        if link.first_admin:
            if (
                tenant.onboarded
                or user.id != tenant.first_admin_id
                or user.role != "super_admin"
                or purpose != "activate"
            ):
                raise invalid_link()
            tenant.onboarded = True
            tenant.revision += 1
        elif not tenant.onboarded:
            raise invalid_link()
        tenancy.audit_scope(session, user)
        if user.role not in (*tenancy.STAFF, "customer"):
            raise invalid_link()
        user.status = "active"
        user.password_hash = encoded
        user.password_changed_at = link.used_at = utcnow()
        await revoke_sessions(session, user.id, "password_set")
        audit.record_audit(
            session,
            "web.anonymous",
            "invitation.consume",
            "invitation",
            link.id,
            {"user_id": str(user.id), "purpose": purpose},
        )


@asynccontextmanager
async def new_identity(request, db, actor):
    """Rate-limit uniqueness probes independently of sign-in. Keep failure audit only."""
    limiter = request.app.state.invite_limiter
    domain = str(actor.tenant_id or "platform")
    account = str(actor.id)
    retry = limiter.reserve(domain, account)
    failure = None
    if retry:
        failure = GatewayError(
            429,
            "邀请尝试过多，请稍后再试",
            "rate_limit_error",
            "invite_rate_limited",
            {"Retry-After": str(retry)},
        )
    else:
        try:
            async with db.begin_nested():
                yield
        except IntegrityError:
            failure = GatewayError(
                409, "账号组合不可用", "invalid_request_error", "identity_unavailable"
            )
        finally:
            limiter.finish(domain, account, failed=failure is not None)
    if failure:
        # The caller must leave the outer transaction normally to retain this audit.
        audit.record_audit(db, account, "invitation.denied", "user", actor.id, result="failure")
        await db.commit()
        raise failure
