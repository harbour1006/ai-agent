"""Local-only super administrator provisioning and emergency recovery."""

import argparse
import asyncio
import getpass
import warnings

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import record_audit
from app.core.passwords import hash_password, normalize, validate_identity
from app.db.models import User, UserInvitation, UserSession, utcnow


def _prompt() -> str:
    try:
        with warnings.catch_warnings():
            # Never fall back to reading a password from an echoing terminal.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("New password: ")
            if password != getpass.getpass("Confirm new password: "):
                raise ValueError("passwords do not match")
            return password
    except (EOFError, OSError, getpass.GetPassWarning, KeyboardInterrupt):
        raise ValueError("hidden password input unavailable or cancelled") from None


async def _recover(session: AsyncSession, username: str) -> User:
    admins = (
        await session.scalars(
            select(User)
            .where(User.role == "super_admin", User.status == "active")
            .with_for_update()
        )
    ).all()
    if len(admins) != 1 or admins[0].username_normalized != normalize(username):
        raise ValueError("recovery requires the sole active super administrator")
    user = admins[0]
    now = utcnow()
    await session.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason="admin_recovery")
    )
    await session.execute(
        update(UserInvitation)
        .where(
            UserInvitation.user_id == user.id,
            UserInvitation.used_at.is_(None),
            UserInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    return user


async def run_identity(args: argparse.Namespace, sessions: async_sessionmaker) -> int:
    bootstrap = args.action == "bootstrap-admin"
    if bootstrap:
        validate_identity(args.username, args.email)
    else:
        try:
            target = await asyncio.to_thread(
                input, "Confirm recovery by typing the target username: "
            )
        except (KeyboardInterrupt, EOFError, OSError):
            raise ValueError("confirmation cancelled") from None
        if normalize(target) != normalize(args.username):
            raise ValueError("administrator confirmation mismatch")
    encoded = await hash_password(_prompt())
    try:
        async with sessions.begin() as session:
            if session.get_bind().dialect.name == "sqlite":
                await session.execute(text("BEGIN IMMEDIATE"))
            else:
                await session.execute(text("SELECT pg_advisory_xact_lock(80600)"))
            if bootstrap:
                if await session.scalar(select(User.id).limit(1)) is not None:
                    raise ValueError("users already exist; initialization denied")
                user = User(
                    username=args.username.strip(),
                    username_normalized=normalize(args.username),
                    email=args.email.strip(),
                    email_normalized=normalize(args.email),
                    display_name=args.username.strip(),
                    role="super_admin",
                    status="active",
                )
                session.add(user)
            else:
                user = await _recover(session, args.username)
            user.password_hash = encoded
            user.password_changed_at = utcnow()
            await session.flush()
            record_audit(
                session,
                args.operator,
                "user.bootstrap_admin" if bootstrap else "user.recover_admin",
                "user",
                user.id,
                {"source": "cli"},
            )
    except SQLAlchemyError:
        # SQLAlchemy errors can include bound parameters (including password hashes).
        raise ValueError("administrator database operation failed") from None
    print(f"{args.action} completed: {user.id}")
    return 0
