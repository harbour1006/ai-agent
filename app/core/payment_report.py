"""Read-only reconciliation of mock payments, paid orders and gross top-up credits."""

from dataclasses import dataclass, field
from datetime import datetime
from itertools import groupby
from uuid import UUID

from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import LedgerEntry, MockPaymentTransaction, TopupOrder


@dataclass
class Total:
    count: int = 0
    amount_micro: int = 0

    def add(self, amount: int) -> None:
        self.count += 1
        self.amount_micro += amount


@dataclass
class PaymentReport:
    transactions: Total = field(default_factory=Total)
    orders: Total = field(default_factory=Total)
    topups: Total = field(default_factory=Total)
    reversals: Total = field(default_factory=Total)
    reversal_details: list[str] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)

    def compare(
        self,
        order_id: UUID,
        tx: MockPaymentTransaction | None,
        order: TopupOrder | None,
        entries: list[LedgerEntry],
    ) -> None:
        def mismatch(reason: str) -> None:
            self.differences.append(f"order_id={order_id} {reason}")

        if tx is None:
            mismatch("missing transaction")
        elif tx.status != "paid":
            mismatch(f"transaction status={tx.status}")
        else:
            self.transactions.add(tx.amount_micro)
            if tx.paid_at is None:
                mismatch("missing transaction paid_at")

        if order is None:
            mismatch("missing order")
        elif order.status != "paid":
            mismatch(f"order status={order.status}")
        else:
            self.orders.add(order.amount_micro)
            if order.paid_at is None or order.credited_at is None:
                mismatch("missing order paid_at or credited_at")

        if tx and order:
            for name in ("customer_id", "amount_micro", "transaction_id", "currency", "merchant"):
                actual, recorded = getattr(tx, name), getattr(order, name)
                if actual != recorded:
                    mismatch(f"{name} transaction={actual!r} order={recorded!r}")
            if order.channel != "mock":
                mismatch(f"channel={order.channel!r}")

        if not entries:
            mismatch("missing topup")
        elif len(entries) > 1:
            mismatch(f"duplicate topup count={len(entries)}")
        source = tx or order
        for entry in entries:
            self.topups.add(entry.amount_micro)
            if source:
                for name in ("customer_id", "amount_micro"):
                    actual, expected = getattr(entry, name), getattr(source, name)
                    if actual != expected:
                        mismatch(f"entry_id={entry.id} {name}={actual} expected={expected}")


async def reconcile_payments(
    session: AsyncSession, start: datetime, end: datetime
) -> PaymentReport:
    """Attribute a payment to exactly one [start, end) window, even after late credit."""
    tx, order, entry = MockPaymentTransaction, TopupOrder, LedgerEntry

    def in_range(column):
        return and_(column >= start, column < end)

    from app.core.report_scope import legacy_only
    from app.core.tenancy import operating_owner
    from app.db.models import Customer, Merchant, OrderScope

    owner = operating_owner.get()
    allowed = select(OrderScope.order_id).where(OrderScope.tenant_id == owner)
    companies = select(Customer.id).where(Customer.tenant_id == owner)
    merchants = select(Merchant.identity).where(Merchant.tenant_id == owner)
    # An orphan has no channel payment date. Fall back to the dates on the other two sides.
    # The outer joins fetch counterparts without any date filter in the same DB snapshot.
    candidates = union(
        select(tx.order_id).where(
            *(
                (tx.merchant.in_(merchants), tx.customer_id.in_(companies))
                if owner
                else (legacy_only(),)
            ),
            tx.status == "paid",
            in_range(func.coalesce(tx.paid_at, tx.created_at)),
        ),
        select(order.id).where(
            *(
                (order.id.in_(allowed), order.customer_id.in_(companies))
                if owner
                else (legacy_only(),)
            ),
            order.status == "paid",
            or_(
                in_range(func.coalesce(order.paid_at, order.created_at)),
                in_range(order.credited_at),
            ),
        ),
        select(entry.topup_order_id).where(
            *((entry.customer_id.in_(companies),) if owner else (legacy_only(),)),
            entry.entry_type == "topup",
            in_range(entry.created_at),
        ),
    ).cte("candidates")
    oid = candidates.c.order_id
    rows = (
        select(oid, tx, order, entry)
        .select_from(candidates)
        .outerjoin(
            tx,
            and_(
                tx.order_id == oid,
                *(
                    (tx.customer_id.in_(companies), tx.merchant.in_(merchants))
                    if owner
                    else (legacy_only(),)
                ),
            ),
        )
        .outerjoin(
            order,
            and_(
                order.id == oid,
                *(
                    (order.id.in_(allowed), order.customer_id.in_(companies))
                    if owner
                    else (legacy_only(),)
                ),
            ),
        )
        .outerjoin(
            entry,
            and_(
                entry.topup_order_id == oid,
                entry.entry_type == "topup",
                *((entry.customer_id.in_(companies),) if owner else (legacy_only(),)),
            ),
        )
        .where(or_(tx.paid_at.is_(None), tx.status != "paid", in_range(tx.paid_at)))
        .order_by(oid, entry.id)
    )
    report = PaymentReport()
    for order_id, group in groupby(await session.execute(rows), key=lambda row: row[0]):
        linked = list(group)
        _, transaction, gateway_order, _ = linked[0]
        report.compare(order_id, transaction, gateway_order, [e for _, _, _, e in linked if e])

    # A reversal belongs to its own posting day; never net it against the original payment.
    original = aliased(LedgerEntry)
    reversals = (
        select(original.topup_order_id, entry.id, entry.amount_micro)
        .join(original, original.id == entry.reverses_entry_id)
        .where(
            *(
                (entry.customer_id.in_(companies), original.customer_id == entry.customer_id)
                if owner
                else (legacy_only(),)
            ),
            entry.entry_type == "reversal",
            original.entry_type == "topup",
            in_range(entry.created_at),
        )
        .order_by(entry.created_at, entry.id)
    )
    for order_id, entry_id, amount in await session.execute(reversals):
        report.reversals.add(amount)
        report.reversal_details.append(
            f"order_id={order_id} entry_id={entry_id} amount_micro={amount}"
        )
    return report
