"""Customer / API key persistence. Used by the gateway (auth) and by scripts/gwctl.py."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.keys import generate_key
from app.db.models import (
    CUSTOMER_ACTIVE,
    CUSTOMER_DISABLED,
    KEY_ACTIVE,
    KEY_REVOKED,
    ApiKey,
    Customer,
    utcnow,
)


@dataclass(frozen=True)
class Principal:
    """An authenticated, active key of an active customer."""

    key_id: uuid.UUID
    customer_id: uuid.UUID
    key_hash: str
    allowed_models: tuple[str, ...]
    rpm_limit: int
    concurrency_limit: int

    def allows(self, model_id: str) -> bool:
        allowed = {m.lower() for m in self.allowed_models}
        return "*" in allowed or model_id.lower() in allowed


class NotFoundError(LookupError):
    pass


class Repository:
    def __init__(self, sessions: async_sessionmaker) -> None:
        self._sessions = sessions

    # --- auth (hot path: one query, no caching so revocation is immediate) ------------------

    async def find_principal(self, key_hash: str) -> Principal | None:
        stmt = (
            select(ApiKey)
            .join(Customer, Customer.id == ApiKey.customer_id)
            .where(
                ApiKey.key_hash == key_hash,
                ApiKey.status == KEY_ACTIVE,
                Customer.status == CUSTOMER_ACTIVE,
            )
        )
        async with self._sessions() as session:
            key = (await session.execute(stmt)).scalar_one_or_none()
        if key is None:
            return None
        return Principal(
            key_id=key.id,
            customer_id=key.customer_id,
            key_hash=key.key_hash,
            allowed_models=tuple(key.allowed_models or ()),
            rpm_limit=key.rpm_limit,
            concurrency_limit=key.concurrency_limit,
        )

    async def is_key_usable(self, key_id: uuid.UUID) -> bool:
        stmt = (
            select(ApiKey.id)
            .join(Customer, Customer.id == ApiKey.customer_id)
            .where(
                ApiKey.id == key_id,
                ApiKey.status == KEY_ACTIVE,
                Customer.status == CUSTOMER_ACTIVE,
            )
        )
        async with self._sessions() as session:
            return (await session.execute(stmt)).first() is not None

    async def touch_last_used(self, key_id: uuid.UUID, when: datetime | None = None) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=when or utcnow())
            )

    # --- management (gwctl) -----------------------------------------------------------------

    async def create_customer(self, name: str) -> Customer:
        async with self._sessions.begin() as session:
            customer = Customer(name=name, status=CUSTOMER_ACTIVE, created_at=utcnow())
            session.add(customer)
        return customer

    async def list_customers(self) -> Sequence[Customer]:
        async with self._sessions() as session:
            stmt = select(Customer).order_by(Customer.created_at)
            return (await session.execute(stmt)).scalars().all()

    async def set_customer_status(self, customer_id: uuid.UUID, enabled: bool) -> None:
        status = CUSTOMER_ACTIVE if enabled else CUSTOMER_DISABLED
        async with self._sessions.begin() as session:
            result = await session.execute(
                update(Customer).where(Customer.id == customer_id).values(status=status)
            )
            if result.rowcount == 0:
                raise NotFoundError(f"customer {customer_id} not found")

    async def issue_key(
        self,
        customer_id: uuid.UUID,
        name: str,
        allowed_models: list[str],
        rpm_limit: int,
        concurrency_limit: int,
    ) -> tuple[ApiKey, str]:
        """Create a key. Returns (row, plaintext); the plaintext is not kept anywhere."""
        new = generate_key()
        async with self._sessions.begin() as session:
            if await session.get(Customer, customer_id) is None:
                raise NotFoundError(f"customer {customer_id} not found")
            key = ApiKey(
                customer_id=customer_id,
                name=name,
                key_prefix=new.prefix,
                key_last4=new.last4,
                key_hash=new.key_hash,
                status=KEY_ACTIVE,
                allowed_models=list(allowed_models),
                rpm_limit=rpm_limit,
                concurrency_limit=concurrency_limit,
                created_at=utcnow(),
            )
            session.add(key)
        return key, new.plaintext

    async def list_keys(self, customer_id: uuid.UUID | None = None) -> Sequence[ApiKey]:
        stmt = select(ApiKey).order_by(ApiKey.created_at)
        if customer_id is not None:
            stmt = stmt.where(ApiKey.customer_id == customer_id)
        async with self._sessions() as session:
            return (await session.execute(stmt)).scalars().all()

    async def revoke_key(self, key_id: uuid.UUID) -> None:
        async with self._sessions.begin() as session:
            key = await session.get(ApiKey, key_id)
            if key is None:
                raise NotFoundError(f"key {key_id} not found")
            if key.status != KEY_REVOKED:
                key.status = KEY_REVOKED
                key.revoked_at = utcnow()

    async def update_key(
        self,
        key_id: uuid.UUID,
        *,
        rpm_limit: int | None = None,
        concurrency_limit: int | None = None,
        allowed_models: list[str] | None = None,
    ) -> ApiKey:
        async with self._sessions.begin() as session:
            key = await session.get(ApiKey, key_id)
            if key is None:
                raise NotFoundError(f"key {key_id} not found")
            if rpm_limit is not None:
                key.rpm_limit = rpm_limit
            if concurrency_limit is not None:
                key.concurrency_limit = concurrency_limit
            if allowed_models is not None:
                key.allowed_models = list(allowed_models)
        return key
