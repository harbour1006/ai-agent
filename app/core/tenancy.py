"""Separate identity, rehearsal management and verified single-owner business."""

import json
import os
import re
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.keys import KEY_PREFIX
from app.db.models import Tenant, TestGrant, User

# Bound only after authentication or by an explicit local task. Never used to
# select a legacy credential or to authenticate a Key.
operating_owner = ContextVar("operating_owner", default=None)


def business_scope(*, active=True):
    owner = operating_owner.get()
    if owner is None:
        from app.core.report_scope import legacy_only

        return legacy_scope(active=active).where(legacy_only())
    return tenant_scope(owner, active=active)


def tenant_scope(owner, *, active=True):
    from app.db.models import OperatingScope

    if not owner:
        raise ValueError("missing tenant scope")
    stmt = (
        select(Tenant.id)
        .join(OperatingScope, OperatingScope.tenant_id == Tenant.id)
        .where(Tenant.id == owner, Tenant.onboarded)
    )
    return stmt.where(Tenant.status == "active") if active else stmt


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
    if not db.info.get("operating"):
        from sqlalchemy import inspect

        from app.db.models import OperatingScope

        if await db.run_sync(
            lambda s: inspect(s.connection()).has_table("operating_scopes")
        ) and await db.scalar(select(OperatingScope.tenant_id).limit(1)):
            return None
    return await db.scalar(legacy_scope(active=active))


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


async def rehearsal(db: AsyncSession, tenant: Tenant) -> tuple[str, ...] | None:
    """None denies management. Empty grants permit inventory but no new grants."""
    if (
        not isolated(db.get_bind().engine.url)
        or tenant.self_operated
        or not tenant.onboarded
        or tenant.status != "active"
        or not tenant.first_admin_id
    ):
        return None
    if not await db.scalar(
        select(User.id).where(
            User.id == tenant.first_admin_id,
            User.tenant_id == tenant.id,
            User.role == "super_admin",
        )
    ):
        return None
    exercise = db.info.get("exercise")
    if exercise:
        return () if tenant.id in exercise.owners else None
    # A separate B-only CLI/process must not mutate already confirmed D grants.
    if not os.environ.get("MT_B_TENANTS"):
        return None
    revision = await db.scalar(text("SELECT version_num FROM alembic_version"))
    if revision not in ("0011", "0013", "0014", "0015"):
        return None
    if revision in ("0014", "0015"):
        from app.db.models import OperatingScope

        if await db.get(OperatingScope, tenant.id):
            return None
    if revision != "0011" and await db.scalar(
        select(TestGrant.customer_id).where(TestGrant.tenant_id == tenant.id).limit(1)
    ):
        return None
    try:
        data = json.loads(os.environ.get("MT_B_TENANTS", "{}"), object_pairs_hook=_unique)
        models = data[str(tenant.id)]
        if (
            not isinstance(models, list)
            or any(
                not isinstance(m, str)
                or m.startswith(KEY_PREFIX)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}", m)
                for m in models
            )
            or len({m.lower() for m in models}) != len(models)
        ):
            return None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return tuple(models)


async def check_identity(db: AsyncSession, user_id: UUID):
    row = (
        await db.execute(select(User.tenant_id, User.role).where(User.id == user_id))
    ).one_or_none()
    denied = (False, False, None)
    if row is None:
        return denied
    if row.role == "platform_admin":
        return row.tenant_id is None, False, None
    if not row.tenant_id or row.role not in (*STAFF, "customer"):
        return denied
    tenant = await db.get(Tenant, row.tenant_id, with_for_update={"read": True})
    if not tenant or not tenant.onboarded or tenant.status != "active":
        return denied
    business = tenant.legacy_verified and tenant.self_operated and tenant.id == await verified(db)
    models = await rehearsal(db, tenant)
    return row.role in STAFF or business or models is not None, business, models


async def grant_ids(actor, request, db=None):
    if actor.business_open:
        from app.core.catalog import routes

        return [m.id for m in await routes(request, db)]
    if actor.directory_open:
        from app.core.directory import routes

        if db is None:
            async with request.app.state.sessions() as session:
                return await grant_ids(actor, request, session)
        return [m.id for m in await routes(db, actor.tenant_id, management=True)]
    return list(actor.rehearsal_models or ())


def business_audit_scope(db: AsyncSession) -> str | None:
    # Only call for operations admitted by the single-business compatibility guard.
    owner = operating_owner.get() or binding()
    return str(owner) if owner and isolated(db.get_bind().engine.url) else None


def audit_scope(db: AsyncSession, user: User):
    db.info["identity_scope"] = str(user.tenant_id) if user.tenant_id else "platform"
