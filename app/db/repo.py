"""Customer / API key persistence. Used by the gateway (auth) and by scripts/gwctl.py."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import case, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import audit, tenancy
from app.core.audit import record_audit
from app.core.keys import generate_key
from app.db.models import (
    CUSTOMER_ACTIVE,
    CUSTOMER_DISABLED,
    HOLD_HELD,
    HOLD_RELEASED,
    HOLD_SETTLED,
    KEY_ACTIVE,
    KEY_REVOKED,
    LEDGER_CHARGE,
    LEDGER_CREDIT,
    LEDGER_DEBIT,
    LEDGER_REVERSAL,
    USAGE_ESTIMATED,
    ApiKey,
    BalanceHold,
    Customer,
    CustomerBalance,
    CustomerPolicy,
    LedgerEntry,
    UsageRecord,
    User,
    UserInvitation,
    UserSession,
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

    tenant_id: uuid.UUID | None = None
    authorization_epoch: tuple[int, ...] = ()
    customer_models: tuple[str, ...] | None = None
    customer_rpm: int | None = None
    customer_concurrency: int | None = None

    def allows(self, model_id: str) -> bool:
        if self.customer_models is not None and model_id.lower() not in self.customer_models:
            return False
        allowed = {m.lower() for m in self.allowed_models}
        return "*" in allowed or model_id.lower() in allowed


class NotFoundError(LookupError):
    pass


class LedgerError(ValueError):
    """A ledger operation that is not allowed (e.g. reversing an entry twice)."""


@dataclass(frozen=True)
class HoldResult:
    ok: bool
    available_micro: int  # balance - reserved before the hold (for logs and 402)


@dataclass(frozen=True)
class SettleResult:
    charged_micro: int
    balance_after_micro: int | None  # None when the balance did not change
    already_settled: bool = False


@dataclass(frozen=True)
class BalanceView:
    customer_id: uuid.UUID
    balance_micro: int
    reserved_micro: int

    @property
    def available_micro(self) -> int:
        return self.balance_micro - self.reserved_micro


@dataclass(frozen=True)
class BalanceMismatch:
    customer_id: uuid.UUID
    balance_micro: int
    ledger_sum_micro: int
    reserved_micro: int
    held_sum_micro: int


@dataclass(frozen=True)
class UsageSummary:
    requests: int
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    amount: Decimal
    cost_amount: Decimal
    estimated: int
    needs_reconcile: int


class ManagementConflict(ValueError):
    pass


def key_settings(key: ApiKey) -> dict:
    return {
        "allowed_models": list(key.allowed_models),
        "rpm_limit": key.rpm_limit,
        "concurrency_limit": key.concurrency_limit,
    }


async def lock_key_writer(session):
    # SQLite lacks row locks. The web paths already start an immediate transaction.
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(text("BEGIN IMMEDIATE"))


class Management:
    """Customer and key changes within the caller's transaction, shared by CLI and web."""

    def __init__(
        self, session: AsyncSession, operator: str | None, *, owner: uuid.UUID, web: bool = False
    ):
        self.session = session
        self.operator = operator
        self.web = web
        if not owner:
            raise NotFoundError("missing scope")
        self.owner = owner
        session.info["identity_scope"] = str(owner)

    async def scope(self):
        tenant = await self.session.get(tenancy.Tenant, self.owner, with_for_update={"read": True})
        if tenant and self.owner == await tenancy.verified(self.session):
            return None
        models = await tenancy.rehearsal(self.session, tenant) if tenant else None
        if models is not None and self.session.info.get("exercise"):
            from app.core.directory import routes

            return {r.id.lower() for r in await routes(self.session, self.owner, management=True)}
        if models is None:
            raise NotFoundError("business scope denied")
        return {m.lower() for m in models}

    @staticmethod
    def check_models(grants, models):
        if grants is not None and ("*" in models or not {m.lower() for m in models} <= grants):
            raise ManagementConflict("customer_policy_conflict")

    def _audit(
        self, action: str, kind: str, target: uuid.UUID, details: dict | None = None
    ) -> None:
        if self.operator is not None:
            details = {"source": "web" if self.web else "cli", **(details or {})}
            audit.record_audit(self.session, self.operator, action, kind, target, details)

    async def customer(self, customer_id: uuid.UUID) -> Customer:
        await self.scope()
        customer = await self.session.scalar(
            select(Customer)
            .where(Customer.id == customer_id, Customer.tenant_id == self.owner)
            .with_for_update()
        )
        if customer is None:
            raise NotFoundError(f"customer {customer_id} not found")
        return customer

    async def active_customer(self, customer_id: uuid.UUID) -> Customer:
        customer = await self.customer(customer_id)
        if customer.status != CUSTOMER_ACTIVE:
            raise ManagementConflict("customer_disabled")
        return customer

    async def editable_key(self, key_id: uuid.UUID) -> ApiKey:
        # Always lock customer before key so disablement and revocation cannot race an edit.
        await self.scope()
        owner = await self.session.scalar(
            select(ApiKey.customer_id).where(ApiKey.id == key_id, ApiKey.tenant_id == self.owner)
        )
        if owner is None:
            raise NotFoundError(f"key {key_id} not found")
        await self.active_customer(owner)
        key = await self.session.scalar(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.tenant_id == self.owner)
            .with_for_update()
        )
        if not key or key.customer_id != owner:
            raise NotFoundError(f"key {key_id} not found")
        if key.status == KEY_REVOKED:
            raise ManagementConflict("key_revoked")
        return key

    async def create_customer(self, name: str) -> Customer:
        now = utcnow()
        await self.scope()
        owner = self.owner
        customer = Customer(tenant_id=owner, name=name, status=CUSTOMER_ACTIVE, created_at=now)
        self.session.add(customer)
        await self.session.flush()
        self.session.add(
            CustomerBalance(
                customer_id=customer.id, balance_micro=0, reserved_micro=0, updated_at=now
            )
        )
        self._audit("customer.create", "customer", customer.id)
        return customer

    async def set_customer_status(self, customer_id: uuid.UUID, enabled: bool) -> None:
        status = CUSTOMER_ACTIVE if enabled else CUSTOMER_DISABLED
        customer = await self.customer(customer_id)
        if customer.status == status:
            return
        if self.owner != tenancy.binding():
            from app.core.directory import advance

            await advance(self.session, customer_id)
        customer.status = status
        if not enabled:
            members = select(User.id).where(
                User.customer_id == customer_id, User.tenant_id == self.owner
            )
            now = utcnow()
            await self.session.execute(
                update(UserSession)
                .where(UserSession.user_id.in_(members), UserSession.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason="customer_disabled")
            )
            await self.session.execute(
                update(UserInvitation)
                .where(
                    UserInvitation.user_id.in_(members),
                    UserInvitation.used_at.is_(None),
                    UserInvitation.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
        action = "customer.enable" if enabled else "customer.disable"
        self._audit(action, "customer", customer_id)

    async def issue_key(
        self,
        customer_id: uuid.UUID,
        name: str,
        allowed_models: list[str],
        rpm_limit: int,
        concurrency_limit: int,
    ) -> tuple[ApiKey, str]:
        """Create a key. Returns (row, plaintext); the plaintext is not kept anywhere."""
        await self.active_customer(customer_id)
        self.check_models(await self.scope(), allowed_models)
        policy = await self.session.get(CustomerPolicy, customer_id)
        if policy:
            count = await self.session.scalar(
                select(func.count(ApiKey.id)).where(
                    ApiKey.tenant_id == self.owner,
                    ApiKey.customer_id == customer_id,
                    ApiKey.status == KEY_ACTIVE,
                )
            )
            if count >= policy.max_keys or not policy.permits(
                allowed_models, rpm_limit, concurrency_limit
            ):
                raise ManagementConflict("customer_policy_conflict")
        testing = self.session.info.get("exercise")
        exercise = testing and self.owner in testing.owners
        if exercise:
            from app.core.directory import confirmed

            if not testing.permits(self.owner, customer_id) or not await confirmed(
                self.session, self.owner, policy
            ):
                raise ManagementConflict("customer_policy_conflict")
        new = generate_key()
        key = ApiKey(
            tenant_id=self.owner,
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
        self.session.add(key)
        await self.session.flush()
        details = {
            "customer_id": str(customer_id),
            "rpm_limit": rpm_limit,
            "concurrency_limit": concurrency_limit,
            "model_count": len(allowed_models),
        }
        if self.web:
            details["allowed_models"] = allowed_models
        if exercise:
            from app.core.directory import key_type

            self.session.add(
                key_type(self.session)(key_id=key.id, tenant_id=self.owner, customer_id=customer_id)
            )
        self._audit("key.issue", "key", key.id, details)
        return key, new.plaintext

    async def revoke_key(self, key_id: uuid.UUID) -> None:
        await self.scope()
        cid = await self.session.scalar(
            select(ApiKey.customer_id).where(ApiKey.id == key_id, ApiKey.tenant_id == self.owner)
        )
        if not cid:
            raise NotFoundError("key not found")
        await self.customer(cid)
        key = await self.session.scalar(
            select(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.tenant_id == self.owner)
            .with_for_update()
        )
        if key is None:
            raise NotFoundError(f"key {key_id} not found")
        if key.status != KEY_REVOKED:
            key.status = KEY_REVOKED
            key.revoked_at = utcnow()
            self._audit("key.revoke", "key", key_id)

    async def update_key(
        self,
        key: ApiKey,
        *,
        rpm_limit: int | None = None,
        concurrency_limit: int | None = None,
        allowed_models: list[str] | None = None,
    ) -> ApiKey:
        if key.tenant_id != self.owner:
            raise NotFoundError("key not found")
        if allowed_models is not None:
            self.check_models(await self.scope(), allowed_models)
        policy = await self.session.get(CustomerPolicy, key.customer_id)
        if policy and not policy.permits(
            allowed_models if allowed_models is not None else key.allowed_models,
            rpm_limit or key.rpm_limit,
            concurrency_limit or key.concurrency_limit,
        ):
            raise ManagementConflict("customer_policy_conflict")
        if self.owner != tenancy.binding():
            from app.core.directory import advance

            await advance(self.session, key.customer_id)
        before = key_settings(key)
        changes = {}
        if rpm_limit is not None:
            changes["rpm_limit"] = rpm_limit
            key.rpm_limit = rpm_limit
        if concurrency_limit is not None:
            changes["concurrency_limit"] = concurrency_limit
            key.concurrency_limit = concurrency_limit
        if allowed_models is not None:
            changes["model_count"] = len(allowed_models)
            key.allowed_models = list(allowed_models)
        if self.web:
            changes = {"before": before, "after": key_settings(key)}
        self._audit("key.update", "key", key.id, changes)
        return key


class Repository:
    def __init__(
        self, sessions: async_sessionmaker, *, management_owner: uuid.UUID | None = None
    ) -> None:
        self._sessions = sessions
        self._owner = management_owner or tenancy.binding()

    # --- auth (hot path: one query, no caching so revocation is immediate) ------------------

    async def find_principal(self, key_hash: str) -> Principal | None:
        stmt = (
            select(ApiKey, CustomerPolicy)
            .join(
                Customer,
                (Customer.id == ApiKey.customer_id) & (Customer.tenant_id == ApiKey.tenant_id),
            )
            .outerjoin(
                CustomerPolicy,
                (CustomerPolicy.customer_id == Customer.id)
                & (CustomerPolicy.tenant_id == Customer.tenant_id),
            )
            .where(
                ApiKey.key_hash == key_hash,
                ApiKey.status == KEY_ACTIVE,
                Customer.status == CUSTOMER_ACTIVE,
                Customer.tenant_id.in_(tenancy.legacy_scope()),
            )
        )
        async with self._sessions() as session:
            if not tenancy.isolated(session.get_bind().engine.url):
                return None
            row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return None
        key, policy = row
        return Principal(
            customer_models=tuple(m.lower() for m in policy.allowed_models) if policy else None,
            customer_rpm=policy.rpm_limit if policy else None,
            customer_concurrency=policy.concurrency_limit if policy else None,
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
            .join(
                Customer,
                (Customer.id == ApiKey.customer_id) & (Customer.tenant_id == ApiKey.tenant_id),
            )
            .where(
                ApiKey.id == key_id,
                ApiKey.status == KEY_ACTIVE,
                Customer.status == CUSTOMER_ACTIVE,
                Customer.tenant_id.in_(tenancy.legacy_scope()),
            )
        )
        async with self._sessions() as session:
            return (await session.execute(stmt)).first() is not None

    async def touch_last_used(self, key_id: uuid.UUID, when: datetime | None = None) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(ApiKey)
                .where(
                    ApiKey.id == key_id, ApiKey.tenant_id.in_(tenancy.legacy_scope(active=False))
                )
                .values(last_used_at=when or utcnow())
            )

    # --- management (gwctl) -----------------------------------------------------------------

    async def create_customer(self, name: str, *, operator: str | None = None) -> Customer:
        async with self._sessions.begin() as session:
            changes = Management(session, operator, owner=self._owner)
            return await changes.create_customer(name)

    async def list_customers(self) -> Sequence[Customer]:
        async with self._sessions() as session:
            await Management(session, None, owner=self._owner).scope()
            stmt = (
                select(Customer)
                .where(Customer.tenant_id == self._owner)
                .order_by(Customer.created_at)
            )
            return (await session.execute(stmt)).scalars().all()

    async def set_customer_status(
        self, customer_id: uuid.UUID, enabled: bool, *, operator: str | None = None
    ) -> None:
        async with self._sessions.begin() as session:
            changes = Management(session, operator, owner=self._owner)
            return await changes.set_customer_status(customer_id, enabled)

    async def issue_key(
        self,
        customer_id: uuid.UUID,
        name: str,
        allowed_models: list[str],
        rpm_limit: int,
        concurrency_limit: int,
        *,
        operator: str | None = None,
    ) -> tuple[ApiKey, str]:
        """Create a key. Returns (row, plaintext); the plaintext is not kept anywhere."""
        async with self._sessions.begin() as session:
            await lock_key_writer(session)
            changes = Management(session, operator, owner=self._owner)
            return await changes.issue_key(
                customer_id, name, allowed_models, rpm_limit, concurrency_limit
            )

    async def list_keys(self, customer_id: uuid.UUID | None = None) -> Sequence[ApiKey]:
        stmt = select(ApiKey).where(ApiKey.tenant_id == self._owner).order_by(ApiKey.created_at)
        if customer_id is not None:
            stmt = stmt.where(ApiKey.customer_id == customer_id)
        async with self._sessions() as session:
            await Management(session, None, owner=self._owner).scope()
            return (await session.execute(stmt)).scalars().all()

    async def revoke_key(self, key_id: uuid.UUID, *, operator: str | None = None) -> None:
        async with self._sessions.begin() as session:
            changes = Management(session, operator, owner=self._owner)
            return await changes.revoke_key(key_id)

    async def update_key(
        self,
        key_id: uuid.UUID,
        *,
        rpm_limit: int | None = None,
        concurrency_limit: int | None = None,
        allowed_models: list[str] | None = None,
        operator: str | None = None,
    ) -> ApiKey:
        async with self._sessions.begin() as session:
            await lock_key_writer(session)
            changes = Management(session, operator, owner=self._owner)
            return await changes.update_key(
                await changes.editable_key(key_id),
                rpm_limit=rpm_limit,
                concurrency_limit=concurrency_limit,
                allowed_models=allowed_models,
            )

    # --- usage records (stage 3) ----------------------------------------------------------

    async def insert_usage_record(self, values: dict) -> None:
        async with self._sessions.begin() as session:
            session.add(UsageRecord(**values))

    async def usage_records(
        self,
        *,
        customer_id: uuid.UUID | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Sequence[UsageRecord]:
        stmt = select(UsageRecord).order_by(UsageRecord.started_at)
        if customer_id is not None:
            stmt = stmt.where(UsageRecord.customer_id == customer_id)
        if start is not None:
            stmt = stmt.where(UsageRecord.started_at >= start)
        if end is not None:
            stmt = stmt.where(UsageRecord.started_at < end)
        async with self._sessions() as session:
            return (await session.execute(stmt)).scalars().all()

    async def usage_summary(
        self, customer_id: uuid.UUID, start: datetime, end: datetime
    ) -> UsageSummary:
        """Totals for records with start <= started_at < end (UTC)."""
        r = UsageRecord
        stmt = select(
            func.count(),
            func.coalesce(func.sum(r.prompt_tokens), 0),
            func.coalesce(func.sum(r.cached_tokens), 0),
            func.coalesce(func.sum(r.completion_tokens), 0),
            func.coalesce(func.sum(r.reasoning_tokens), 0),
            func.coalesce(func.sum(r.amount), 0),
            func.coalesce(func.sum(r.cost_amount), 0),
            func.coalesce(func.sum(case((r.usage_source == USAGE_ESTIMATED, 1), else_=0)), 0),
            func.coalesce(func.sum(case((r.needs_reconcile, 1), else_=0)), 0),
        ).where(r.customer_id == customer_id, r.started_at >= start, r.started_at < end)
        async with self._sessions() as session:
            row = (await session.execute(stmt)).one()
        return UsageSummary(
            requests=int(row[0]),
            prompt_tokens=int(row[1]),
            cached_tokens=int(row[2]),
            completion_tokens=int(row[3]),
            reasoning_tokens=int(row[4]),
            amount=_decimal(row[5]),
            cost_amount=_decimal(row[6]),
            estimated=int(row[7]),
            needs_reconcile=int(row[8]),
        )


# --- balances and ledger (stage 4) ------------------------------------------------------------


async def _change_balance(
    session: AsyncSession, customer_id: uuid.UUID, delta_micro: int, reserved_delta: int = 0
) -> int:
    """Atomically add to balance (and reserved); returns the new balance."""
    result = await session.execute(
        update(CustomerBalance)
        .where(CustomerBalance.customer_id == customer_id)
        .values(
            balance_micro=CustomerBalance.balance_micro + delta_micro,
            reserved_micro=CustomerBalance.reserved_micro + reserved_delta,
            updated_at=utcnow(),
        )
        .returning(CustomerBalance.balance_micro)
    )
    balance = result.scalar_one_or_none()
    if balance is None:
        raise NotFoundError(f"no balance account for customer {customer_id}")
    return balance


class BalanceRepository:
    """Money operations. Every balance change and its ledger entry share one transaction."""

    def __init__(self, sessions: async_sessionmaker, *, owners=frozenset()) -> None:
        self._sessions = sessions
        self.owners = owners

    def scope(self, active):
        if not self.owners:
            return tenancy.legacy_scope(active=active)
        from app.db.models import OperatingScope, Tenant

        q = (
            select(Tenant.id)
            .join(OperatingScope, OperatingScope.tenant_id == Tenant.id)
            .where(Tenant.id.in_(self.owners), Tenant.onboarded)
        )
        return q.where(Tenant.status == "active") if active else q

    async def hold(
        self, request_id: str, customer_id: uuid.UUID, amount_micro: int, *, snapshot=None
    ) -> HoldResult:
        """Reserve ``amount_micro`` if the available balance covers it (one atomic UPDATE)."""
        async with self._sessions.begin() as session:
            if self.owners:
                from app.db.models import RequestScope

                if (
                    not snapshot
                    or uuid.UUID(snapshot["owner"]) not in self.owners
                    or amount_micro < 0
                ):
                    raise ValueError("scope mismatch")
                tid = uuid.UUID(snapshot["owner"])
                if not await session.scalar(
                    select(Customer.id)
                    .where(
                        Customer.id == customer_id,
                        Customer.tenant_id == tid,
                        Customer.status == "active",
                    )
                    .with_for_update(read=True)
                ):
                    raise ValueError("inactive customer")
                snapshot = {
                    **snapshot,
                    "environment": "demo",
                    "purpose": "enterprise" if tid != tenancy.binding() else "self",
                    "reserved_micro": amount_micro,
                }
                session.add(
                    RequestScope(
                        request_id=request_id,
                        tenant_id=tid,
                        customer_id=customer_id,
                        subject=session.info["operating"].subjects[tid],
                        key_id=uuid.UUID(snapshot["key"]),
                        snapshot=snapshot,
                    )
                )
                await session.flush()
            result = await session.execute(
                update(CustomerBalance)
                .where(
                    CustomerBalance.customer_id == customer_id,
                    CustomerBalance.customer_id.in_(self._legacy_customers(session, active=True)),
                    CustomerBalance.balance_micro - CustomerBalance.reserved_micro >= amount_micro,
                )
                .values(
                    reserved_micro=CustomerBalance.reserved_micro + amount_micro,
                    updated_at=utcnow(),
                )
                .returning(CustomerBalance.balance_micro, CustomerBalance.reserved_micro)
            )
            row = result.one_or_none()
            if row is None:
                current = await session.scalar(
                    select(CustomerBalance).where(
                        CustomerBalance.customer_id == customer_id,
                        CustomerBalance.customer_id.in_(
                            self._legacy_customers(session, active=True)
                        ),
                    )
                )
                available = (
                    0 if current is None else (current.balance_micro - current.reserved_micro)
                )
                if self.owners:
                    await session.rollback()
                return HoldResult(False, available)
            session.add(
                BalanceHold(
                    request_id=request_id,
                    customer_id=customer_id,
                    amount_micro=amount_micro,
                    status=HOLD_HELD,
                    created_at=utcnow(),
                )
            )
            return HoldResult(True, row.balance_micro - row.reserved_micro + amount_micro)

    async def settle(
        self, request_id: str, customer_id: uuid.UUID, charge_micro: int, usage_values: dict
    ) -> SettleResult:
        """One transaction: usage record, charge entry (if > 0), balance, hold. Idempotent."""
        if charge_micro < 0:
            raise ValueError("charge must not be negative")
        try:
            async with self._sessions.begin() as session:
                if (
                    not tenancy.isolated(session.get_bind().engine.url)
                    or usage_values.get("request_id") != request_id
                    or usage_values.get("customer_id") != customer_id
                    or not await session.scalar(
                        self._original_hold(
                            request_id, customer_id, usage_values.get("key_id")
                        ).with_for_update(of=BalanceHold)
                    )
                ):
                    raise ValueError("settlement scope mismatch")
                if self.owners:
                    from app.core.billing import to_micro
                    from app.db.models import RequestScope

                    anchor = await session.get(RequestScope, request_id)
                    if (
                        not anchor
                        or anchor.customer_id != customer_id
                        or anchor.key_id != usage_values["key_id"]
                        or to_micro(usage_values["amount"]) != charge_micro
                    ):
                        raise ValueError("settlement mismatch")
                    from app.db.models import Dispatch

                    if charge_micro and not await session.get(Dispatch, request_id):
                        raise ValueError("charge without verified dispatch")
                    snap = anchor.snapshot
                    hold = await session.get(BalanceHold, request_id)
                    if (
                        not hold
                        or hold.status == HOLD_RELEASED
                        or hold.amount_micro != snap["reserved_micro"]
                        or snap["environment"] != "demo"
                        or str(anchor.tenant_id) != snap["owner"]
                    ):
                        raise ValueError("unknown hold")
                    if (
                        str(usage_values.get("sale_version_id")) != snap["sale"]
                        or str(usage_values.get("cost_version_id")) != snap["cost"]
                        or usage_values["model"].lower() != snap["model"]
                        or usage_values.get("channel_id") != snap["channel"]
                        or usage_values.get("config_revision") != snap["revision"]
                        or (
                            usage_values.get("sent_model")
                            and usage_values["sent_model"].lower() != snap["sent_model"].lower()
                        )
                        or any(Decimal(v) != usage_values[k] for k, v in snap["prices"].items())
                    ):
                        raise ValueError("snapshot mismatch")
                    prior = await session.scalar(
                        select(UsageRecord).where(UsageRecord.request_id == request_id)
                    )
                    if prior:
                        if (
                            prior.customer_id != customer_id
                            or prior.key_id != anchor.key_id
                            or prior.amount != usage_values["amount"]
                            or prior.sale_version_id != usage_values["sale_version_id"]
                            or prior.cost_version_id != usage_values["cost_version_id"]
                            or any(
                                getattr(prior, field) != usage_values[field]
                                for field in (
                                    "cost_amount",
                                    "model",
                                    "prompt_tokens",
                                    "completion_tokens",
                                    "cached_tokens",
                                    "outcome",
                                    "usage_source",
                                )
                            )
                        ):
                            raise ValueError("conflicting replay")
                        return SettleResult(0, None, True)
                now = utcnow()
                closed = await session.execute(
                    update(BalanceHold)
                    .where(
                        BalanceHold.request_id == request_id,
                        BalanceHold.status == HOLD_HELD,
                        BalanceHold.customer_id == customer_id,
                    )
                    .values(status=HOLD_SETTLED, closed_at=now)
                    .returning(BalanceHold.amount_micro)
                )
                released = closed.scalar_one_or_none() or 0  # 0 if the sweeper released it
                balance_after = None
                if charge_micro or released:
                    balance_after = await _change_balance(
                        session, customer_id, -charge_micro, -released
                    )
                if charge_micro:
                    session.add(
                        LedgerEntry(
                            customer_id=customer_id,
                            entry_type=LEDGER_CHARGE,
                            amount_micro=-charge_micro,
                            balance_after_micro=balance_after,
                            request_id=request_id,
                            created_at=now,
                        )
                    )
                session.add(UsageRecord(**usage_values))
        except IntegrityError:
            # A previous attempt may have committed (e.g. the connection dropped after COMMIT).
            if not self.owners and await self._usage_record_exists(
                request_id, customer_id, usage_values["key_id"]
            ):
                return SettleResult(0, None, already_settled=True)
            raise
        return SettleResult(charge_micro, balance_after)

    def _legacy_customers(self, session: AsyncSession, *, active: bool):
        if not tenancy.isolated(session.get_bind().engine.url):
            raise NotFoundError("business scope unavailable")
        return select(Customer.id).where(Customer.tenant_id.in_(self.scope(active)))

    def _original_hold(self, request_id: str, customer_id: uuid.UUID, key_id: uuid.UUID):
        return (
            select(BalanceHold.request_id)
            .join(Customer, Customer.id == BalanceHold.customer_id)
            .join(ApiKey, ApiKey.customer_id == Customer.id)
            .where(
                BalanceHold.request_id == request_id,
                Customer.id == customer_id,
                ApiKey.id == key_id,
                ApiKey.tenant_id == Customer.tenant_id,
                Customer.tenant_id.in_(self.scope(False)),
            )
        )

    async def recovery_owner(
        self, request_id: str, customer_id: uuid.UUID, key_id: uuid.UUID
    ) -> bool:
        # Never use the current price, key status or tenant status to reinterpret a hold.
        async with self._sessions() as session:
            if not tenancy.isolated(session.get_bind().engine.url):
                return False
            match = self._original_hold(request_id, customer_id, key_id)
            if not await session.scalar(match):
                return False
            if self.owners:
                from app.db.models import RequestScope

                evidence = await session.get(RequestScope, request_id)
                if (
                    not evidence
                    or evidence.key_id != key_id
                    or evidence.customer_id != customer_id
                    or evidence.tenant_id not in self.owners
                ):
                    return False
            previous = (
                await session.execute(
                    select(UsageRecord.customer_id, UsageRecord.key_id).where(
                        UsageRecord.request_id == request_id
                    )
                )
            ).one_or_none()
            return previous is None or tuple(previous) == (customer_id, key_id)

    async def _usage_record_exists(
        self, request_id: str, customer_id: uuid.UUID, key_id: uuid.UUID
    ) -> bool:
        async with self._sessions() as session:
            stmt = select(UsageRecord.id).where(
                UsageRecord.request_id == request_id,
                UsageRecord.customer_id == customer_id,
                UsageRecord.key_id == key_id,
                UsageRecord.customer_id.in_(self._legacy_customers(session, active=False)),
            )
            return (await session.execute(stmt)).first() is not None

    async def release_hold(self, request_id: str) -> int:
        """Release a hold still held (no charge). Returns the released amount (0 if none)."""
        async with self._sessions.begin() as session:
            if self.owners:
                from app.db.models import Dispatch, RequestScope

                anchor = await session.get(RequestScope, request_id)
                hold = await session.get(BalanceHold, request_id, with_for_update=True)
                if (
                    not anchor
                    or not hold
                    or anchor.tenant_id not in self.owners
                    or anchor.customer_id != hold.customer_id
                    or await session.get(Dispatch, request_id)
                ):
                    return 0
            result = await session.execute(
                update(BalanceHold)
                .where(
                    BalanceHold.request_id == request_id,
                    BalanceHold.status == HOLD_HELD,
                    BalanceHold.customer_id.in_(self._legacy_customers(session, active=False)),
                )
                .values(status=HOLD_RELEASED, closed_at=utcnow())
                .returning(BalanceHold.customer_id, BalanceHold.amount_micro)
            )
            row = result.one_or_none()
            if row is None:
                return 0
            await _change_balance(session, row.customer_id, 0, -row.amount_micro)
            return row.amount_micro

    async def held_holds(self, created_before: datetime | None = None) -> Sequence[BalanceHold]:
        stmt = select(BalanceHold).where(BalanceHold.status == HOLD_HELD)
        if created_before is not None:
            stmt = stmt.where(BalanceHold.created_at < created_before)
        async with self._sessions() as session:
            stmt = stmt.where(
                BalanceHold.customer_id.in_(self._legacy_customers(session, active=False))
            )
            return (await session.execute(stmt.order_by(BalanceHold.created_at))).scalars().all()

    async def adjust(
        self,
        customer_id: uuid.UUID,
        amount_micro: int,
        reason: str,
        operator: str,
    ) -> LedgerEntry:
        async with self._sessions.begin() as session:
            return await post_manual(session, customer_id, amount_micro, reason, operator)

    async def reverse(self, entry_id: uuid.UUID, reason: str, operator: str) -> LedgerEntry:
        async with self._sessions.begin() as session:
            original = await session.scalar(
                select(LedgerEntry).where(
                    LedgerEntry.id == entry_id,
                    LedgerEntry.customer_id.in_(self._legacy_customers(session, active=True)),
                )
            )
            if original is None:
                raise NotFoundError(f"ledger entry {entry_id} not found")
            return await post_manual(
                session, original.customer_id, -original.amount_micro, reason, operator, original
            )

    async def balance(self, customer_id: uuid.UUID) -> BalanceView:
        async with self._sessions() as session:
            row = await session.get(CustomerBalance, customer_id)
        if row is None:
            raise NotFoundError(f"no balance account for customer {customer_id}")
        return BalanceView(customer_id, row.balance_micro, row.reserved_micro)

    async def ledger(
        self,
        customer_id: uuid.UUID,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> Sequence[LedgerEntry]:
        stmt = select(LedgerEntry).where(LedgerEntry.customer_id == customer_id)
        if start is not None:
            stmt = stmt.where(LedgerEntry.created_at >= start)
        if end is not None:
            stmt = stmt.where(LedgerEntry.created_at < end)
        async with self._sessions() as session:
            stmt = stmt.order_by(LedgerEntry.created_at, LedgerEntry.balance_after_micro)
            return (await session.execute(stmt)).scalars().all()

    async def verify_legacy(self) -> list[BalanceMismatch]:
        return await self._verify(full_inventory=False)

    async def verify(self) -> list[BalanceMismatch]:
        """Explicit offline test inventory only; never exposed by tenant commands."""
        return await self._verify(full_inventory=True)

    async def _verify(self, *, full_inventory: bool) -> list[BalanceMismatch]:
        """balance == sum(ledger) and reserved == sum(held holds), for every customer."""
        if not full_inventory:
            tenants = select(Customer.id).where(Customer.tenant_id.in_(self.scope(True)))
        ledger_sum = (
            select(LedgerEntry.customer_id, func.sum(LedgerEntry.amount_micro).label("total"))
            .where(*(() if full_inventory else (LedgerEntry.customer_id.in_(tenants),)))
            .group_by(LedgerEntry.customer_id)
            .subquery()
        )
        held_sum = (
            select(BalanceHold.customer_id, func.sum(BalanceHold.amount_micro).label("total"))
            .where(
                BalanceHold.status == HOLD_HELD,
                *(() if full_inventory else (BalanceHold.customer_id.in_(tenants),)),
            )
            .group_by(BalanceHold.customer_id)
            .subquery()
        )
        stmt = (
            select(
                CustomerBalance.customer_id,
                CustomerBalance.balance_micro,
                func.coalesce(ledger_sum.c.total, 0),
                CustomerBalance.reserved_micro,
                func.coalesce(held_sum.c.total, 0),
            )
            .outerjoin(ledger_sum, ledger_sum.c.customer_id == CustomerBalance.customer_id)
            .outerjoin(held_sum, held_sum.c.customer_id == CustomerBalance.customer_id)
        )
        async with self._sessions() as session:
            missing = (
                select(Customer.id)
                .outerjoin(CustomerBalance, CustomerBalance.customer_id == Customer.id)
                .where(CustomerBalance.customer_id.is_(None))
            )
            if not full_inventory:
                missing = missing.where(
                    Customer.id.in_(self._legacy_customers(session, active=True))
                )
            if await session.scalar(missing.limit(1)):
                raise LedgerError("missing balance account")
            if not full_inventory:
                stmt = stmt.where(
                    CustomerBalance.customer_id.in_(self._legacy_customers(session, active=True))
                )
            rows = (await session.execute(stmt)).all()
        return [
            BalanceMismatch(row[0], row[1], int(row[2]), row[3], int(row[4]))
            for row in rows
            if row[1] != int(row[2]) or row[3] != int(row[4])
        ]


def _decimal(value: object) -> Decimal:
    # SUM over NUMERIC is Decimal on PostgreSQL; the SQLite test fallback may give int/float.
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value)).quantize(Decimal("0.00000001"))


async def post_manual(
    session: AsyncSession,
    customer_id: uuid.UUID,
    amount_micro: int,
    reason: str,
    operator: str,
    original: LedgerEntry | None = None,
    *,
    web_details: dict | None = None,
) -> LedgerEntry:
    """Caller owns the transaction. Serialize CLI and web reversals on the balance row."""
    if not amount_micro or not -(2**63) <= amount_micro < 2**63:
        raise LedgerError("amount must not be zero or out of range")
    owner = tenancy.operating_owner.get()
    if owner is None:
        # Historical 0011/0013 rehearsal copies have no EF tables. verified()
        # refuses mixed operating copies and requires an isolated legacy binding.
        owner = await tenancy.verified(session)
        if not owner:
            raise NotFoundError("customer not found")
    elif not await session.scalar(tenancy.tenant_scope(owner).with_for_update(read=True)):
        raise NotFoundError("customer not found")
    if not await session.scalar(
        select(Customer.id)
        .where(Customer.id == customer_id, Customer.tenant_id == owner)
        .with_for_update(read=True)
    ):
        raise NotFoundError("customer not found")
    account = await session.get(CustomerBalance, customer_id, with_for_update=True)
    if account is None:
        raise NotFoundError(f"no balance account for customer {customer_id}")
    kind = LEDGER_CREDIT if amount_micro > 0 else LEDGER_DEBIT
    details = {"customer_id": str(customer_id), "amount_micro": amount_micro, "source": "cli"}
    if web_details is not None:
        details.update(web_details, source="web")
    if original:
        if original.entry_type == LEDGER_REVERSAL:
            raise LedgerError("a reversal cannot be reversed")
        if original.customer_id != customer_id or amount_micro != -original.amount_micro:
            raise LedgerError("invalid reversal")
        if await session.scalar(
            select(LedgerEntry.id).where(LedgerEntry.reverses_entry_id == original.id)
        ):
            raise LedgerError(f"ledger entry {original.id} has already been reversed")
        kind = LEDGER_REVERSAL
        details["reverses_entry_id"] = str(original.id)
    if not -(2**63) <= account.balance_micro + amount_micro < 2**63:
        raise LedgerError("balance overflow")
    after = await _change_balance(session, customer_id, amount_micro)
    entry = LedgerEntry(
        customer_id=customer_id,
        entry_type=kind,
        amount_micro=amount_micro,
        balance_after_micro=after,
        reverses_entry_id=original.id if original else None,
        reason=reason,
        operator=operator,
        created_at=utcnow(),
    )
    session.add(entry)
    await session.flush()
    record_audit(
        session,
        operator,
        "ledger.reverse" if original else f"balance.{kind}",
        "ledger_entry",
        entry.id,
        details,
    )
    return entry
