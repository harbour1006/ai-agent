"""Mock checkout CLI and three-way reconciliation (T5.3, T5.7)."""

import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.payment_report import PaymentReport
from app.db.models import AuditEvent, Base, LedgerEntry, MockPaymentTransaction, TopupOrder
from app.db.repo import Repository
from app.db.session import create_engine, create_session_factory
from scripts import gwctl
from tests.conftest import make_settings
from tests.mt_seed import SELF, self_tenant

START = datetime(2026, 12, 16, 16, tzinfo=UTC)  # Dec 17 midnight in Beijing
END = START + timedelta(days=1)
COMMAND = ["payments", "reconcile", "--from", "2026-12-17", "--to", "2026-12-17"]


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    # Isolated SQLite file: deliberately inconsistent rows must not affect balance fixtures.
    url = f"sqlite+aiosqlite:///{tmp_path / 'gateway_test.sqlite3'}"
    monkeypatch.setenv("MT_ISOLATED_TENANT_ID", str(SELF))
    monkeypatch.setenv("DATABASE_URL", url)
    settings = make_settings(
        "http://127.0.0.1:9999",
        url,
        app_env="test",
        mock_payment_enabled=True,
        mock_payment_secret=SecretStr(secrets.token_hex(32)),
        mock_merchant_id="demo",
    )
    monkeypatch.setattr(gwctl, "Settings", lambda: settings)
    engine = create_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with create_session_factory(engine).begin() as db:
            db.add(self_tenant())
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


def payment(paid_at=START, credited_at=START):
    oid = uuid4()
    fields = dict(
        customer_id=uuid4(),
        amount_micro=10_000_000,
        currency="CNY",
        merchant="demo",
        status="paid",
        transaction_id=str(uuid4()),
        created_at=paid_at - timedelta(minutes=1),
        paid_at=paid_at,
    )
    tx = MockPaymentTransaction(order_id=oid, **fields)
    order = TopupOrder(
        id=oid,
        channel="mock",
        credited_at=credited_at,
        expires_at=paid_at + timedelta(minutes=29),
        **fields,
    )
    entry = LedgerEntry(
        id=uuid4(),
        customer_id=tx.customer_id,
        topup_order_id=oid,
        entry_type="topup",
        amount_micro=tx.amount_micro,
        balance_after_micro=tx.amount_micro,
        created_at=credited_at,
    )
    return tx, order, entry


async def test_day_boundaries_late_credit_and_reversals(sessions, capsys):
    tx, order, entry = payment(START, END)
    reversal = LedgerEntry(
        customer_id=entry.customer_id,
        entry_type="reversal",
        reverses_entry_id=entry.id,
        amount_micro=-entry.amount_micro,
        balance_after_micro=0,
        created_at=END,
    )
    async with sessions.begin() as session:
        session.add_all([tx, order, entry, reversal])
        session.add_all(payment(END, END))
        session.add_all(payment(START - timedelta(seconds=1), START))
        for kind, amount in [("credit", 100), ("charge", -100)]:
            session.add(
                LedgerEntry(
                    customer_id=entry.customer_id,
                    entry_type=kind,
                    amount_micro=amount,
                    balance_after_micro=0,
                    created_at=START,
                )
            )
    for day in ("2026-12-17", "2026-12-18"):
        assert await gwctl.main_async(["payments", "reconcile", "--from", day, "--to", day]) == 0
        output = capsys.readouterr().out
        for side in ("transactions", "orders", "topups"):
            assert f"{side} count=1 amount_micro=10000000" in output
        if day == "2026-12-18":
            assert "reversals count=1 amount_micro=-10000000" in output
            assert f"REVERSAL order_id={order.id}" in output
        else:
            assert "reversals count=0 amount_micro=0" in output


async def test_orphans_and_conflicts_are_reported_not_repaired(sessions, capsys):
    tx, order, entry = payment()
    tx.customer_id = uuid4()
    order.transaction_id = str(uuid4())
    order.amount_micro += 10_000
    entry.amount_micro += 1
    lone_tx, lone_order, lone_entry = payment()[0], payment()[1], payment()[2]
    paid, pending, _ = payment()
    pending.status = "pending"
    unpaid, booked, credit = payment()
    unpaid.status = "closed"
    unpaid.paid_at = None
    async with sessions.begin() as session:
        session.add_all(
            [
                tx,
                order,
                entry,
                lone_tx,
                lone_order,
                lone_entry,
                paid,
                pending,
                unpaid,
                booked,
                credit,
            ]
        )
    assert await gwctl.main_async(COMMAND) == 1
    output = capsys.readouterr().out
    assert f"order_id={lone_tx.order_id} missing order" in output
    assert f"order_id={lone_order.id} missing transaction" in output
    assert f"order_id={lone_order.id} missing topup" in output
    assert f"order_id={lone_entry.topup_order_id} missing transaction" in output
    assert "order status=pending" in output
    assert "transaction status=closed" in output
    for field in ("amount_micro", "customer_id", "transaction_id"):
        assert f"order_id={order.id} {field}" in output
    assert f"entry_id={entry.id} amount_micro=" in output
    assert await gwctl.main_async(COMMAND) == 1
    assert capsys.readouterr().out == output


def test_duplicate_topup_in_imported_rows():
    # Exercise detection without weakening the unique constraint on real ledger entries.
    tx, order, entry = payment()
    report = PaymentReport()
    report.compare(order.id, tx, order, [entry, entry])
    assert report.topups.count == 2
    assert report.orders.count == report.transactions.count == 1
    assert report.differences == [f"order_id={order.id} duplicate topup count=2"]


async def test_refuse_invalid_interval_and_disabled_commands(sessions):
    assert await gwctl.main_async([*COMMAND[:-1], "2026-12-16"]) == 2
    gwctl.Settings().mock_payment_enabled = False
    assert await gwctl.main_async(COMMAND) == 2
    assert (
        await gwctl.main_async(
            ["topup", "create", "--operator", "alice", "--customer", str(uuid4()), "--amount", "10"]
        )
        == 2
    )


async def test_paid_order_reconciles_with_balance(sessions, capsys):
    from app.core.payments import Payments
    from app.db.repo import BalanceRepository

    customer = await Repository(sessions).create_customer("demo")
    payments = Payments(sessions, gwctl.Settings())
    order = await payments.create(customer.id, None, "10.00")
    raw, signature = await payments.pay(order.id)
    await payments.notify(raw, signature)
    order = await payments.get(order.id)
    day = order.paid_at.replace(tzinfo=UTC).astimezone(gwctl.BEIJING).date().isoformat()
    assert await gwctl.main_async(["payments", "reconcile", "--from", day, "--to", day]) == 0
    assert "topups count=1 amount_micro=10000000" in capsys.readouterr().out
    assert not await BalanceRepository(sessions).verify()


async def test_cli_creates_only_pending_order(sessions, capsys):
    customer = await Repository(sessions).create_customer("demo")
    command = ["topup", "create", "--operator", "alice", "--customer", str(customer.id), "--amount"]
    assert await gwctl.main_async([*command, "10.001"]) == 2
    assert await gwctl.main_async([*command, "10.00"]) == 0
    async with sessions() as session:
        order = (await session.scalars(select(TopupOrder))).one()
        audit = (await session.scalars(select(AuditEvent))).one()
        assert (audit.operator, audit.action, audit.object_id) == (
            "alice",
            "topup.create",
            str(order.id),
        )
        assert audit.details == {
            "amount_micro": 10_000_000,
            "customer_id": str(customer.id),
            "channel": "mock",
        }
        assert order.key_id is None and order.customer_id == customer.id
        assert order.amount_micro == 10_000_000 and order.status == "pending"
        assert await session.scalar(select(LedgerEntry)) is None
    output = capsys.readouterr().out
    assert f"order_id={order.id}" in output
    assert f"payment_url={gwctl.Settings().mock_base_url}/mock/checkout/{order.id}#" in output
