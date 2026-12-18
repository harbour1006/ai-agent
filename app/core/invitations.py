"""One-time web credentials. All mutations and their audit records share a transaction."""

import hashlib
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import audit
from app.core.errors import GatewayError
from app.core.passwords import hash_password
from app.db.models import Customer, User, UserInvitation, UserSession, utcnow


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


async def active_customer(session: AsyncSession, customer_id: UUID) -> bool:
    # Also serialize against CLI customer disable, which updates this row first.
    return (
        await session.scalar(
            select(Customer.status).where(Customer.id == customer_id).with_for_update()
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
        {"user_id": str(target.id), "purpose": purpose},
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


async def consume(sessions: async_sessionmaker, token: str, password: str, purpose: str) -> None:
    # Reject unknown tokens before Argon2; never hold a transaction during hashing.
    async with sessions() as session:
        subject = (
            await session.execute(
                _pending(token, purpose)
                .join(User, User.id == UserInvitation.user_id)
                .with_only_columns(User.id, User.customer_id)
            )
        ).one_or_none()
        if subject is None:
            raise invalid_link()
    try:
        encoded = await hash_password(password)
    except ValueError:
        raise GatewayError(
            400, "密码应为 12～128 个字符", "invalid_request_error", "invalid_password"
        ) from None
    async with sessions.begin() as session:
        await lock_admin(session)
        if subject.customer_id and not await active_customer(session, subject.customer_id):
            raise invalid_link()
        user = await session.get(User, subject.id, with_for_update=True)
        expected = "invited" if purpose == "activate" else "reset_required"
        if not user or user.status != expected or user.customer_id != subject.customer_id:
            raise invalid_link()
        link = await session.scalar(_pending(token, purpose).with_for_update())
        if not link:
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
