"""Explicit offline multi-owner runtime. No default merchant or exercise wallet."""

import json
import os
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core import tenancy
from app.core.billing import Settler
from app.core.errors import GatewayError
from app.core.payments import Payments, _unique_fields
from app.db.models import Merchant, OperatingScope, OrderScope
from app.db.repo import BalanceRepository


class Operating:
    reports = True

    def __init__(self, owners, signers):
        self.scopes = frozenset(owners)
        self.owners = self.scopes - {tenancy.binding()}
        self.signers = signers
        self.services = {}
        self.active = {}

    def permits(self, owner, cid):
        # The caller already verified the immutable composite enterprise reference.
        return owner in self.owners and bool(cid)

    async def start(self, settings, sessions, service, alerter):
        if (
            not service
            or not self.scopes
            or os.environ.get("MT_B_TENANTS")
            or settings.settlement_journal_path.name != "ef-settlement.jsonl"
        ):
            raise ValueError("invalid operational environment")
        self.primary = sessions
        self.service = service
        async with sessions() as db:
            if await db.scalar(text("SELECT version_num FROM alembic_version")) != "0015":
                raise ValueError("schema mismatch")
            self.subjects = dict(
                (await db.execute(select(OperatingScope.tenant_id, OperatingScope.subject))).all()
            )
            if (
                set(self.subjects) != self.scopes
                or await tenancy.verified(db, active=False) not in self.scopes
            ):
                raise ValueError("scope mismatch")
            merchants = (await db.scalars(select(Merchant))).all()
            pending_versions = (
                await db.execute(
                    select(OrderScope.tenant_id, OrderScope.merchant, OrderScope.version).distinct()
                )
            ).all()
        if any(tuple(row) not in self.signers for row in pending_versions):
            raise ValueError("historical merchant verification unavailable")
        if settings.mock_payment_enabled:
            used = {settings.mock_payment_secret.get_secret_value()} | {
                value.get_secret_value() for value in service.secrets.values()
            }
            for m in merchants:
                for (owner, identity, version), secret in self.signers.items():
                    if owner != m.tenant_id or identity != m.identity or version > m.version:
                        continue
                    if len(secret.get_secret_value()) < 32 or secret.get_secret_value() in used:
                        raise ValueError("invalid mock signer")
                    used.add(secret.get_secret_value())
                    config = settings.model_copy(
                        update={"mock_merchant_id": identity, "mock_payment_secret": secret}
                    )
                    self.services[owner, version] = Payments(
                        sessions, config, alerter.scoped(owner), owner=owner, version=version
                    )
                    if version == m.version:
                        self.active[owner] = self.services[owner, version]

        self.balances = BalanceRepository(sessions, owners=self.scopes)
        self.settler = Settler(self.balances, alerter, settings)
        self.alerter = alerter
        await self.settler.recover()
        await self.settler.sweep(older_than_seconds=0)
        self.settler.start_sweeper()
        for hold in await self.balances.held_holds():
            if not self.settler.pending_recovery(hold.request_id):
                alerter.notify("unresolved_hold", {"request_id": hold.request_id})

    async def dispatch(self, db, request_id, principal):
        from app.db.models import BalanceHold, Dispatch, RequestScope

        anchor = await db.get(RequestScope, request_id)
        hold = await db.get(BalanceHold, request_id, with_for_update=True)
        if (
            not anchor
            or not hold
            or hold.status != "held"
            or anchor.key_id != principal.key_id
            or anchor.customer_id != principal.customer_id
            or hold.customer_id != anchor.customer_id
            or anchor.tenant_id != (principal.tenant_id or tenancy.binding())
        ):
            raise ValueError("unverified dispatch")
        db.add(Dispatch(request_id=request_id))

    async def close(self):
        await self.settler.aclose()

    def current(self, owner):
        if owner not in self.active:
            raise GatewayError(503, "模拟收款不可用", "server_error", "merchant_unavailable")
        return self.active[owner]

    async def original(self, oid, owner=None, cid=None):
        async with self.primary() as db:
            query = select(OrderScope).where(OrderScope.order_id == oid)
            if owner is not None:
                query = query.where(OrderScope.tenant_id == owner, OrderScope.customer_id == cid)
            scope = await db.scalar(query)
            service = self.services.get((scope.tenant_id, scope.version)) if scope else None
            if service and service.channel.merchant == scope.merchant:
                return service
        raise GatewayError(404, "订单不可用", "invalid_request_error", "order_not_found")

    async def notify(self, raw, signature):
        import hashlib

        from app.db.models import PaymentCallback, utcnow

        try:
            payload = json.loads(raw.decode(), object_pairs_hook=_unique_fields)
            service = await self.original(UUID(payload["order_id"]))
            if not service.channel.verify(raw, signature):
                raise ValueError
        except (GatewayError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            self.alerter.notify("unassigned_notification", {})
            async with self.primary.begin() as db:
                db.add(
                    PaymentCallback(
                        received_at=utcnow(),
                        channel="mock",
                        verified=False,
                        digest=hashlib.sha256(raw).hexdigest(),
                        fields={},
                        result="unassigned",
                    )
                )
            raise GatewayError(
                400, "通知未核验", "invalid_request_error", "invalid_notification"
            ) from None
        try:
            await service.notify(raw, signature)
        except GatewayError as exc:
            if exc.status_code >= 500:
                raise
            raise GatewayError(
                400, "通知未核验", "invalid_request_error", "invalid_notification"
            ) from None

    async def scan(self):
        for service in self.services.values():
            try:
                await service.scan()
            except (GatewayError, SQLAlchemyError):
                service._alert("scan_failed")
