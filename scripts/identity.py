"""Local-only super administrator provisioning and emergency recovery."""

import argparse
import asyncio
import getpass
import secrets
import warnings

from sqlalchemy import select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import invitations, tenancy
from app.core.audit import record_audit
from app.core.passwords import hash_password, normalize, validate_identity
from app.db.models import Tenant, User, UserInvitation, UserSession, utcnow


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


async def _recover(session: AsyncSession, args) -> User:
    tenant = None
    if not args.platform:
        tenant = await session.scalar(
            select(Tenant).where(Tenant.code == args.tenant).with_for_update()
        )
        if not tenant or not tenant.onboarded:
            raise ValueError("invalid scope")
    role = "platform_admin" if args.platform else "super_admin"
    admins = (
        await session.scalars(
            select(User)
            .where(
                User.role == role,
                User.tenant_id == (tenant.id if tenant else None),
                User.status == "active",
            )
            .with_for_update()
        )
    ).all()
    name = normalize(args.username)
    if args.restore_inactive:
        # Explicit break-glass only. Never activate an unredeemed first invitation.
        if admins:
            raise ValueError("inactive recovery requires zero active administrators")
        user = await session.scalar(
            select(User)
            .where(
                User.role == role,
                User.tenant_id == (tenant.id if tenant else None),
                User.username_normalized == name,
                User.status.in_(("disabled", "reset_required")),
                User.password_changed_at.is_not(None),
            )
            .with_for_update()
        )
        if not user:
            raise ValueError("no previously activated administrator in this scope")
    else:
        if len(admins) != 1 or admins[0].username_normalized != name:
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
    if args.action == "first-admin-code":
        return await first_code(args, sessions)
    bootstrap = args.action == "bootstrap-platform"
    if bootstrap:
        validate_identity(args.username, args.email)
    else:
        try:
            target = await asyncio.to_thread(
                input,
                "Confirm inactive recovery (scope/username): "
                if args.restore_inactive
                else "Confirm recovery by typing the target username: ",
            )
        except (KeyboardInterrupt, EOFError, OSError):
            raise ValueError("confirmation cancelled") from None
        expected = args.username
        if args.restore_inactive:
            expected = f"{'platform' if args.platform else args.tenant}/{args.username}"
        if normalize(target) != normalize(expected):
            raise ValueError("administrator confirmation mismatch")
    encoded = await hash_password(_prompt())
    try:
        async with sessions.begin() as session:
            if session.get_bind().dialect.name == "sqlite":
                await session.execute(text("BEGIN IMMEDIATE"))
            else:
                await session.execute(text("SELECT pg_advisory_xact_lock(80600)"))
            if bootstrap:
                if (
                    await session.scalar(
                        select(User.id).where(User.role == "platform_admin").limit(1)
                    )
                    is not None
                ):
                    raise ValueError("users already exist; initialization denied")
                user = User(
                    username=args.username.strip(),
                    username_normalized=normalize(args.username),
                    email=args.email.strip(),
                    email_normalized=normalize(args.email),
                    display_name=args.username.strip(),
                    role="platform_admin",
                    status="active",
                )
                session.add(user)
            else:
                user = await _recover(session, args)
                user.status = "active"  # flush atomically with the new password hash
            user.password_hash = encoded
            user.password_changed_at = utcnow()
            await session.flush()
            tenancy.audit_scope(session, user)
            record_audit(
                session,
                args.operator,
                "user.bootstrap_admin" if bootstrap else "user.recover_admin",
                "user",
                user.id,
                {"source": "cli"}
                if bootstrap
                else {
                    "source": "cli",
                    "reason_digest": invitations._digest(args.reason),
                    "restore_inactive": args.restore_inactive,
                },
            )
    except SQLAlchemyError:
        # SQLAlchemy errors can include bound parameters (including password hashes).
        raise ValueError("administrator database operation failed") from None
    print(f"{args.action} completed: {user.id}")
    return 0


async def first_code(args, sessions):
    # Verify recipient against an independent approved record, not data from a link.
    try:
        confirmed = await asyncio.to_thread(input, "独立核验接收人后输入 租户代码/用户名 确认: ")
        if confirmed != f"{args.tenant}/{args.username}":
            raise ValueError("confirmation mismatch")
        async with sessions.begin() as db:
            await invitations.lock_admin(db)
            tenant = await db.scalar(
                select(Tenant)
                .where(
                    Tenant.code == args.tenant,
                    Tenant.status == "active",
                    Tenant.onboarded.is_(False),
                    Tenant.revision == args.revision,
                )
                .with_for_update()
            )
            if not tenant or not tenant.first_admin_id:
                raise ValueError("invalid invitation")
            link = await db.scalar(
                select(UserInvitation)
                .join(User, User.id == UserInvitation.user_id)
                .where(
                    User.tenant_id == tenant.id,
                    User.id == tenant.first_admin_id,
                    User.role == "super_admin",
                    User.status == "invited",
                    User.username_normalized == normalize(args.username),
                    User.email_normalized == normalize(args.email),
                    UserInvitation.first_admin.is_(True),
                    UserInvitation.purpose == "activate",
                    UserInvitation.code_digest.is_(None),
                    UserInvitation.used_at.is_(None),
                    UserInvitation.revoked_at.is_(None),
                    UserInvitation.expires_at > utcnow(),
                )
                .with_for_update()
            )
            if not link:
                raise ValueError("invalid invitation")
            code = secrets.token_urlsafe(24)
            link.code_digest = invitations._digest(code)
            db.info["identity_scope"] = "platform"
            record_audit(
                db,
                args.operator,
                "tenant.first_code",
                "invitation",
                link.id,
                {"source": "cli", "tenant_id": str(tenant.id), "revision": tenant.revision},
            )
    except (SQLAlchemyError, EOFError, OSError, KeyboardInterrupt):
        raise ValueError("activation code unavailable") from None
    print(code)
    return 0
