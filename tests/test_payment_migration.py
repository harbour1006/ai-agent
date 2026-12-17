"""Exercise 0004 against a populated, isolated stage 4 database."""

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import IntegrityError

from app.db.models import BalanceHold, Customer, CustomerBalance, LedgerEntry, TopupOrder, utcnow
from tests.test_migrations import _config


def test_payment_upgrade_preserves_stage4_and_guards_downgrade(tmp_path: Path) -> None:
    path = tmp_path / "migration.sqlite"
    config = _config(f"sqlite+aiosqlite:///{path}")
    command.upgrade(config, "0003")
    engine = sa.create_engine(f"sqlite:///{path}")
    customer, other, charge = uuid4(), uuid4(), uuid4()
    now = utcnow()
    with engine.begin() as conn:
        conn.execute(
            sa.insert(Customer), [{"id": customer, "name": "one"}, {"id": other, "name": "two"}]
        )
        conn.execute(
            sa.insert(CustomerBalance).values(
                customer_id=customer, balance_micro=100, reserved_micro=20, updated_at=now
            )
        )
        conn.execute(
            sa.insert(BalanceHold).values(
                customer_id=customer,
                request_id="held",
                amount_micro=20,
                status="held",
                created_at=now,
            )
        )
        old = sa.Table("ledger_entries", sa.MetaData(), autoload_with=conn)
        entry = old.insert().values(customer_id=customer.hex, created_at=now)
        conn.execute(
            entry.values(
                id=uuid4().hex, entry_type="credit", amount_micro=100, balance_after_micro=100
            )
        )
        conn.execute(
            entry.values(
                id=charge.hex,
                entry_type="charge",
                amount_micro=-10,
                balance_after_micro=90,
                request_id="charged",
            )
        )
        conn.execute(
            entry.values(
                id=uuid4().hex,
                entry_type="reversal",
                amount_micro=10,
                balance_after_micro=100,
                reverses_entry_id=charge.hex,
            )
        )
        before = conn.execute(sa.select(old).order_by(old.c.id)).all()

    command.upgrade(config, "0004")
    command.downgrade(config, "0003")
    command.upgrade(config, "0004")
    order = uuid4()
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
        assert conn.execute(sa.select(old).order_by(old.c.id)).all() == before
        assert conn.execute(
            sa.select(CustomerBalance.balance_micro, CustomerBalance.reserved_micro)
        ).one() == (100, 20)
        assert (
            conn.scalar(sa.select(BalanceHold.amount_micro).where(BalanceHold.status == "held"))
            == 20
        )
        insert_order = sa.insert(TopupOrder).values(
            customer_id=customer,
            amount_micro=1_000_000,
            currency="CNY",
            channel="mock",
            merchant="demo",
            status="pending",
            created_at=now,
            expires_at=now + timedelta(minutes=30),
        )
        digest = "a" * 64
        conn.execute(insert_order.values(id=order, idempotency_key=digest, transaction_id="tx"))
        conn.execute(insert_order.values(customer_id=other, idempotency_key=digest))
        with pytest.raises(IntegrityError, match="idempotency_key"):
            conn.execute(insert_order.values(idempotency_key=digest))
        with pytest.raises(IntegrityError, match="transaction_id"):
            conn.execute(insert_order.values(transaction_id="tx"))

        ledger = sa.insert(LedgerEntry).values(
            customer_id=customer, created_at=now, balance_after_micro=1_000_100
        )
        with pytest.raises(IntegrityError, match="request_id"):
            conn.execute(ledger.values(entry_type="charge", amount_micro=-10, request_id="charged"))
        with pytest.raises(IntegrityError, match="reverses_entry_id"):
            conn.execute(
                ledger.values(entry_type="reversal", amount_micro=10, reverses_entry_id=charge)
            )
        topup = ledger.values(entry_type="topup", amount_micro=1_000_000, topup_order_id=order)
        for invalid in (
            topup.values(topup_order_id=None),
            topup.values(amount_micro=0),
            topup.values(entry_type="credit"),
        ):
            with pytest.raises(IntegrityError, match="ck_ledger_entries_topup"):
                conn.execute(invalid)
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            conn.execute(topup.values(topup_order_id=uuid4()))
        conn.execute(topup)
        with pytest.raises(IntegrityError, match="topup_order_id"):
            conn.execute(topup)

    with pytest.raises(RuntimeError, match="topup"):
        command.downgrade(config, "0003")
    with engine.connect() as conn:
        assert (
            conn.scalar(
                sa.select(LedgerEntry.amount_micro).where(LedgerEntry.topup_order_id == order)
            )
            == 1_000_000
        )
        assert conn.scalar(sa.select(TopupOrder.id).where(TopupOrder.id == order)) == order
    engine.dispose()
