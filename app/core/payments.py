"""Local mock payment channel and transactional top-up service (T5.4–6)."""

import hashlib
import hmac
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.alerts import Alerter
from app.core.audit import record_audit
from app.core.errors import GatewayError
from app.core.tenancy import legacy_scope, tenant_scope
from app.db.models import (
    LEDGER_TOPUP,
    ApiKey,
    Customer,
    LedgerEntry,
    MockPaymentTransaction,
    PaymentCallback,
    TopupOrder,
    utcnow,
)
from app.db.repo import _change_balance

logger = logging.getLogger("gateway.payments")


def _invalid(code: str, status: int = 400) -> GatewayError:
    return GatewayError(
        status, code.replace("_", " ").capitalize() + ".", "invalid_request_error", code
    )


def _unavailable() -> GatewayError:
    return GatewayError(
        503, "Payment confirmation unavailable.", "server_error", "payment_unavailable"
    )


def _amount_micro(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value):
        raise _invalid("invalid_amount")
    amount = Decimal(value)
    if not 1 <= amount <= 50_000:
        raise _invalid("invalid_amount")
    return int(amount * 1_000_000)


class PaymentChannel(Protocol):
    def create(self, session: AsyncSession, order: TopupOrder) -> None: ...
    def verify(self, raw: bytes, signature: str) -> bool: ...
    async def query(self, session: AsyncSession, order_id: UUID) -> MockPaymentTransaction: ...


class MockChannel:
    def __init__(self, settings: Settings) -> None:
        self.merchant = settings.mock_merchant_id
        self._secret = settings.mock_payment_secret.get_secret_value().encode()

    def create(self, session: AsyncSession, order: TopupOrder) -> None:
        session.add(
            MockPaymentTransaction(
                order_id=order.id,
                customer_id=order.customer_id,
                amount_micro=order.amount_micro,
                currency=order.currency,
                merchant=order.merchant,
                status="pending",
                transaction_id=uuid4().hex,
                created_at=order.created_at,
                paid_at=None,
            )
        )

    def _sign(self, raw: bytes) -> str:
        return hmac.digest(self._secret, raw, "sha256").hex()

    def verify(self, raw: bytes, signature: str) -> bool:
        return signature.isascii() and hmac.compare_digest(self._sign(raw), signature)

    async def query(self, session: AsyncSession, order_id: UUID) -> MockPaymentTransaction:
        tx = await session.get(MockPaymentTransaction, order_id, with_for_update=True)
        if (
            tx is None
            or tx.status not in ("pending", "paid")
            or (tx.status == "paid") != (tx.paid_at is not None)
        ):
            raise _unavailable()
        return tx

    @staticmethod
    def fields(tx: MockPaymentTransaction) -> dict:
        # Exactly one success event per platform transaction, stable across retries.
        return dict(
            event_id=tx.transaction_id,
            order_id=str(tx.order_id),
            transaction_id=tx.transaction_id,
            channel="mock",
            merchant=tx.merchant,
            currency=tx.currency,
            amount_micro=tx.amount_micro,
            status=tx.status,
        )

    def notification(self, tx: MockPaymentTransaction) -> tuple[bytes, str]:
        raw = json.dumps(self.fields(tx), separators=(",", ":")).encode()
        return raw, self._sign(raw)


def _unique_fields(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


class Payments:
    def __init__(
        self,
        sessions: async_sessionmaker,
        settings: Settings,
        alerter: Alerter | None = None,
        *,
        owner=None,
        version=None,
    ) -> None:
        self.sessions = sessions
        self.owner = owner
        self.version = version
        self.channel = MockChannel(settings)
        self.alerter = alerter

    def scope(self, active=True):
        if self.owner:
            return tenant_scope(self.owner, active=active)
        return legacy_scope(active=active)

    async def _active(self, session, cid):
        if not self.owner:
            return
        if not await session.scalar(
            select(Customer.id)
            .where(
                Customer.id == cid, Customer.status == "active", Customer.tenant_id == self.owner
            )
            .with_for_update(read=True)
        ):
            raise _invalid("customer_not_found", 404)

    def _alert(self, reason: str, order_id: UUID | None = None) -> None:
        fields = {"reason": reason, "order_id": str(order_id) if order_id else None}
        if self.alerter:
            self.alerter.notify("payment_error", fields)
        else:
            logger.error("payment_error", extra={"fields": fields})

    @asynccontextmanager
    async def _transaction(self, *, write: bool = True) -> AsyncIterator[AsyncSession]:
        try:
            async with self.sessions.begin() as session:
                # SQLite ignores FOR UPDATE. Serialize before reading, not after deciding.
                if write and session.get_bind().dialect.name == "sqlite":
                    await session.execute(text("BEGIN IMMEDIATE"))
                yield session
        except GatewayError:
            raise
        except Exception as exc:
            self._alert(type(exc).__name__)
            raise _unavailable() from None

    async def create(
        self,
        customer_id: UUID,
        key_id: UUID | None,
        amount: str,
        idempotency_key: str | None = None,
        *,
        operator: str | None = None,
    ) -> TopupOrder:
        micro = _amount_micro(amount)
        digest = None
        if idempotency_key is not None:
            if not idempotency_key.strip():
                raise _invalid("invalid_idempotency_key")
            digest = hashlib.sha256(idempotency_key.encode()).hexdigest()
            if self.owner and "\x00" in idempotency_key:
                raise _invalid("invalid_idempotency_key")
        async with self._transaction() as session:
            if not await session.scalar(self.scope().with_for_update(read=True)):
                raise _invalid("customer_not_found", 404)
            # Serialize competing first uses of a customer's idempotency key.
            if not await session.scalar(
                select(Customer.id)
                .where(Customer.id == customer_id, Customer.tenant_id.in_(self.scope()))
                .with_for_update()
            ):
                raise _invalid("customer_not_found", 404)
            if key_id is not None and not await session.scalar(
                select(ApiKey.id).where(
                    ApiKey.id == key_id,
                    ApiKey.customer_id == customer_id,
                    ApiKey.tenant_id.in_(self.scope()),
                )
            ):
                raise _invalid("customer_not_found", 404)
            if self.owner and key_id:
                from app.db.models import CustomerPolicy, FundsGrant, OperatingKey

                grant = await session.get(FundsGrant, customer_id)
                key = await session.get(ApiKey, key_id)
                policy = await session.get(CustomerPolicy, customer_id)
                if not key or key.status != "active":
                    raise _invalid("forbidden", 403)
                if (
                    not grant
                    or not policy
                    or grant.revision != policy.revision
                    or not grant.allow_topup
                    or not await session.get(OperatingKey, key_id)
                ):
                    from app.core.tenancy import binding

                    if self.owner != binding():
                        raise _invalid("forbidden", 403)
            await self._active(session, customer_id)
            if digest is not None:
                existing = await session.scalar(
                    select(TopupOrder).where(
                        TopupOrder.customer_id == customer_id, TopupOrder.idempotency_key == digest
                    )
                )
                if existing:
                    if existing.amount_micro != micro:
                        raise _invalid("idempotency_conflict", 409)
                    return existing
            return await self.create_in_session(
                session, customer_id, key_id, micro, digest, operator, source="cli"
            )

    async def create_in_session(
        self, session, customer_id, key_id, micro, digest, operator, *, source
    ):
        """After customer lock, validation and caller-specific idempotency check."""
        now = utcnow()
        oid = uuid4()
        if self.owner:
            from app.db.models import Merchant, OrderScope

            await self._active(session, customer_id)
            merchant = await session.get(Merchant, self.owner, with_for_update={"read": True})
            if (
                not merchant
                or merchant.version != self.version
                or merchant.identity != self.channel.merchant
            ):
                raise _unavailable()
            session.add(
                OrderScope(
                    order_id=oid,
                    tenant_id=self.owner,
                    customer_id=customer_id,
                    merchant=merchant.identity,
                    version=self.version,
                    origin="api" if key_id else source,
                )
            )
            session.info["identity_scope"] = str(self.owner)
            await session.flush()
        order = TopupOrder(
            id=oid,
            customer_id=customer_id,
            key_id=key_id,
            amount_micro=micro,
            currency="CNY",
            channel="mock",
            merchant=self.channel.merchant,
            status="pending",
            transaction_id=None,
            idempotency_key=digest,
            created_at=now,
            expires_at=now + timedelta(minutes=30),
            paid_at=None,
            credited_at=None,
            closed_at=None,
        )
        session.add(order)
        await session.flush()
        self.channel.create(session, order)
        if self.owner and key_id and operator is None:
            operator = "api.key"
        if operator is not None:
            record_audit(
                session,
                operator,
                "topup.create",
                "topup_order",
                order.id,
                {
                    "customer_id": str(customer_id),
                    "amount_micro": micro,
                    "channel": "mock",
                    **(
                        {"source": "api" if key_id else source}
                        if self.owner or source == "web"
                        else {}
                    ),
                },
            )
        return order

    def _owned_orders(self):
        query = TopupOrder.customer_id.in_(
            select(Customer.id).where(Customer.tenant_id.in_(self.scope(active=False)))
        )
        if self.owner:
            from app.db.models import OrderScope

            query = query & TopupOrder.id.in_(
                select(OrderScope.order_id).where(
                    OrderScope.tenant_id == self.owner,
                    OrderScope.merchant == self.channel.merchant,
                    OrderScope.version == self.version,
                )
            )
        return query

    async def get(self, order_id: UUID, customer_id: UUID | None = None) -> TopupOrder:
        async with self._transaction(write=False) as session:
            order = await session.scalar(
                select(TopupOrder).where(self._owned_orders(), TopupOrder.id == order_id)
            )
            if order is None or (customer_id is not None and customer_id != order.customer_id):
                raise _invalid("order_not_found", 404)
            return order

    async def _locked(
        self, session: AsyncSession, order_id: UUID
    ) -> tuple[TopupOrder, MockPaymentTransaction]:
        # Same lock order for pay, cancel, callback and scanner.
        order = await session.scalar(
            select(TopupOrder)
            .where(self._owned_orders(), TopupOrder.id == order_id)
            .with_for_update()
        )
        if order is None:
            raise _invalid("order_not_found", 404)
        tx = await self.channel.query(session, order_id)
        if not (
            order.channel == "mock"
            and order.id == tx.order_id
            and order.customer_id == tx.customer_id
            and order.amount_micro == tx.amount_micro
            and order.currency == tx.currency == "CNY"
            and order.merchant == tx.merchant == self.channel.merchant
            and tx.transaction_id
            and order.transaction_id in (None, tx.transaction_id)
        ):
            self._alert("payment_conflict", order_id)
            raise _invalid("payment_conflict", 409)
        return order, tx

    async def pay(self, order_id: UUID) -> tuple[bytes, str]:
        async with self._transaction() as session:
            if not await session.scalar(self.scope().with_for_update(read=True)):
                raise _invalid("order_not_found", 404)
            order, tx = await self._locked(session, order_id)
            await self._active(session, order.customer_id)
            now = utcnow()
            if order.status != "pending" or order.expires_at.replace(tzinfo=UTC) <= now:
                raise _invalid("order_not_payable", 409)
            if tx.status == "pending":
                tx.status, tx.paid_at = "paid", now
            payload = self.channel.notification(tx)
        # The caller can now deliver (or lose) the notification independently.
        return payload

    async def _credit(
        self, session: AsyncSession, order: TopupOrder, tx: MockPaymentTransaction
    ) -> str:
        if tx.status != "paid" or tx.paid_at is None:
            raise _invalid("payment_not_successful")
        if order.status == "paid":
            if order.transaction_id != tx.transaction_id:
                raise _invalid("payment_conflict", 409)
            return "duplicate"
        if order.status == "closed":
            logger.warning(
                "late_payment",
                extra={"fields": {"order_id": str(order.id), "transaction_id": tx.transaction_id}},
            )
        now = utcnow()
        order.status, order.transaction_id = "paid", tx.transaction_id
        order.paid_at, order.credited_at = tx.paid_at, now
        balance = await _change_balance(session, order.customer_id, order.amount_micro)
        session.add(
            LedgerEntry(
                customer_id=order.customer_id,
                entry_type=LEDGER_TOPUP,
                amount_micro=order.amount_micro,
                balance_after_micro=balance,
                topup_order_id=order.id,
                created_at=now,
            )
        )
        if self.owner:
            session.info["identity_scope"] = str(self.owner)
            record_audit(
                session,
                "mock.notify",
                "topup.credit",
                "topup_order",
                order.id,
                {"source": "mock", "amount_micro": order.amount_micro},
            )
        return "credited"

    async def notify(self, raw: bytes, signature: str) -> None:
        verified = self.channel.verify(raw, signature)
        audit = dict(
            received_at=utcnow(),
            channel="mock",
            verified=verified,
            digest=hashlib.sha256(raw).hexdigest(),
            fields={},
            event_id=None,
            order_id=None,
            transaction_id=None,
        )
        try:
            if not verified:
                raise _invalid("invalid_signature")
            try:
                fields = json.loads(raw.decode(), object_pairs_hook=_unique_fields)
                order_id = UUID(fields["order_id"])
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise _invalid("invalid_notification") from None
            async with self._transaction() as session:
                order, tx = await self._locked(session, order_id)
                expected = self.channel.fields(tx)
                if type(fields.get("amount_micro")) is not int or fields != expected:
                    raise _invalid("notification_conflict")
                result = await self._credit(session, order, tx)
                audit.update(
                    fields=expected,
                    event_id=expected["event_id"],
                    order_id=order.id,
                    transaction_id=tx.transaction_id,
                )
                session.add(PaymentCallback(**audit, result=result))
        except GatewayError as exc:
            self._alert(exc.code or "notification_failed", audit["order_id"])
            # A failed posting has already rolled back. Audit in a fresh transaction.
            async with self._transaction() as session:
                session.add(
                    PaymentCallback(
                        **audit, result="failed" if exc.status_code >= 500 else exc.code
                    )
                )
            raise

    async def _check(self, order_id: UUID, *, cancel: bool) -> TopupOrder:
        async with self._transaction() as session:
            order, tx = await self._locked(session, order_id)
            if tx.status == "paid":
                await self._credit(session, order, tx)
            elif order.status == "pending" and (
                cancel or order.expires_at.replace(tzinfo=UTC) <= utcnow()
            ):
                order.status, order.closed_at = "closed", utcnow()
            return order

    async def cancel(self, order_id: UUID) -> TopupOrder:
        try:
            return await self._check(order_id, cancel=True)
        except GatewayError as exc:
            if exc.status_code >= 500:
                self._alert("cancel_check_failed", order_id)
            raise

    async def scan(self) -> None:
        async with self._transaction(write=False) as session:
            ids = (
                await session.scalars(
                    select(TopupOrder.id).where(
                        self._owned_orders(),
                        TopupOrder.status == "pending",
                        TopupOrder.channel == "mock",
                        TopupOrder.created_at < utcnow() - timedelta(minutes=1),
                    )
                )
            ).all()
        for order_id in ids:
            try:
                await self._check(order_id, cancel=False)
            except GatewayError:
                self._alert("payment_check_failed", order_id)
