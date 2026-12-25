"""Explicit scope for synthetic single-business regression fixtures only."""

from uuid import UUID

from app.core.passwords import hash_password
from app.db.models import Tenant, User
from app.db.session import create_engine, create_session_factory

SELF = UUID("cfaf3b66-c11a-4dbd-9fe3-1b4360df44ec")


def self_mapping(_):
    return dict(id=SELF, code="test-self", name="模拟自营", status="active")


def self_tenant():
    return Tenant(**self_mapping(None), self_operated=True, legacy_verified=True, onboarded=True)


async def seed_portal(url, password):
    engine = create_engine(url)
    try:
        async with create_session_factory(engine).begin() as db:
            db.add(self_tenant())
            await db.flush()
            db.add(
                User(
                    tenant_id=SELF,
                    role="super_admin",
                    username="admin",
                    username_normalized="admin",
                    display_name="admin",
                    email="admin@example.org",
                    email_normalized="admin@example.org",
                    status="active",
                    password_hash=await hash_password(password),
                )
            )
    finally:
        await engine.dispose()
