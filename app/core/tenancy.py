"""MT-A: business tables are still single-owner. No implicit tenant selection."""

import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, Tenant, User

STAFF = ("super_admin", "operator", "finance")


def binding() -> UUID | None:
    try:
        return UUID(os.environ["MT_ISOLATED_TENANT_ID"])
    except (KeyError, ValueError):
        return None


def isolated(url):
    """A copied tenant UUID alone must never unlock business on a different class of DB."""
    if url.query or not url.database:
        return False
    if url.drivername == "sqlite+aiosqlite" and not url.host:
        return Path(url.database).resolve().stem.endswith(("_test", "_rehearsal"))
    return (
        url.drivername == "postgresql+asyncpg"
        and url.host in ("127.0.0.1", "::1")
        and url.database.endswith(("_test", "_rehearsal"))
    )


def legacy_scope(*, active=True):
    query = select(Tenant.id).where(
        Tenant.id == binding(),
        Tenant.onboarded.is_(True),
        Tenant.self_operated.is_(True),
        Tenant.legacy_verified.is_(True),
    )
    if active:
        query = query.where(Tenant.status == "active")
    return query


async def verified(db: AsyncSession, *, active=True) -> UUID | None:
    if not isolated(db.get_bind().engine.url):
        return None
    owner = await db.scalar(legacy_scope(active=active))
    if owner is None or await db.scalar(
        select(Customer.id).where(Customer.tenant_id != owner).limit(1)
    ):
        return None
    return owner


async def check_identity(db: AsyncSession, user_id: UUID) -> tuple[bool, bool]:
    row = (
        await db.execute(select(User.tenant_id, User.role).where(User.id == user_id))
    ).one_or_none()
    if row is None:
        return False, False
    if row.role == "platform_admin":
        return row.tenant_id is None, False
    if not row.tenant_id or row.role not in (*STAFF, "customer"):
        return False, False
    tenant = await db.get(Tenant, row.tenant_id, with_for_update={"read": True})
    if not tenant or not tenant.onboarded or tenant.status != "active":
        return False, False
    business = tenant.legacy_verified and tenant.self_operated and tenant.id == await verified(db)
    return row.role in STAFF or business, business


def business_audit_scope(db: AsyncSession) -> str | None:
    # Only call for operations admitted by the single-business compatibility guard.
    owner = binding()
    return str(owner) if owner and isolated(db.get_bind().engine.url) else None


def audit_scope(db: AsyncSession, user: User):
    db.info["identity_scope"] = str(user.tenant_id) if user.tenant_id else "platform"
