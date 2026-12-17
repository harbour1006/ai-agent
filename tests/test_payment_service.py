"""Mock platform and gateway money boundaries; no real payment or upstream calls."""

import asyncio
import hmac
import json
import secrets
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import event, select

from app.core import payments
from app.core.errors import GatewayError
from app.core.payments import Payments
from app.db.models import LedgerEntry, MockPaymentTransaction, PaymentCallback
from app.db.repo import BalanceRepository
from app.db.session import create_engine, create_session_factory


@pytest.fixture
async def service(db):
    engine = create_engine(db.url)
    secret = secrets.token_hex()
    settings = SimpleNamespace(mock_merchant_id="test", mock_payment_secret=SecretStr(secret))
    try:
        yield (
            Payments(create_session_factory(engine), settings),
            db.create_customer(balance_micro=0),
            secret.encode(),
        )
    finally:
        await engine.dispose()


async def test_create(service, db):
    p, cid, _ = service
    for amount in (0, 1.5, "0", "0.99", "-1", "1.000", "50000.01", "NaN", "1e2", " 1", "1."):
        with pytest.raises(GatewayError, match="Invalid amount"):
            await p.create(cid, None, amount)
    key = secrets.token_hex()
    a, b = await asyncio.gather(p.create(cid, None, "1.00", key), p.create(cid, None, "1", key))
    assert a.id == b.id and a.amount_micro == 1_000_000 and a.idempotency_key != key
    assert a.expires_at - a.created_at == timedelta(minutes=30)
    with pytest.raises(GatewayError) as conflict:
        await p.create(cid, None, "2", key)
    assert conflict.value.status_code == 409
    other = db.create_customer(balance_micro=0)
    assert (await p.create(other, None, "50000.00", key)).amount_micro == 50_000_000_000
    for oid in (a.id, uuid4()):
        with pytest.raises(GatewayError) as missing:
            await p.get(oid, other)
        assert missing.value.status_code == 404


async def test_untrusted_delivery_audited_without_body(service, db):
    p, cid, secret = service
    order = await p.create(cid, None, "10")
    raw, signature = await p.pay(order.id)
    data = json.loads(raw)
    for invalid in (raw + b" ", b"not-json"):
        with pytest.raises(GatewayError):
            await p.notify(invalid, signature)
    changes = dict(
        order_id=str(uuid4()),
        event_id="",
        transaction_id=uuid4().hex,
        channel="other",
        merchant="other",
        amount_micro=10_000_000.0,
        currency="USD",
        status="pending",
        unexpected=secrets.token_hex(),
    )
    bodies = [json.dumps({**data, k: v}).encode() for k, v in changes.items()]
    bodies.extend(
        [
            raw[:-1] + b',"amount_micro":10000000}',
            b"{}",
            b"null",
            b"\xff",
            json.dumps({**data, "amount_micro": 1}).encode(),
        ]
    )
    for body in bodies:
        with pytest.raises(GatewayError):
            await p.notify(body, hmac.digest(secret, body, "sha256").hex())
    assert db.balance(cid).balance_micro == 0 and not db.ledger(cid)
    async with p.sessions() as session:
        rows = (await session.scalars(select(PaymentCallback))).all()
        assert len(rows) == len(bodies) + 2
        assert sum(r.verified for r in rows) == len(bodies)
        assert all(not r.fields and not r.transaction_id and len(r.digest) == 64 for r in rows)


async def test_posting_rollback_retry_and_reversal(service, db):
    p, cid, _ = service
    order = await p.create(cid, None, "4.01")
    payload = await p.pay(order.id)

    def fail(*args):
        raise RuntimeError

    event.listen(LedgerEntry, "before_insert", fail)
    try:
        with pytest.raises(GatewayError) as failure:
            await p.notify(*payload)
        assert failure.value.status_code == 503
    finally:
        event.remove(LedgerEntry, "before_insert", fail)
    assert (await p.get(order.id)).status == "pending"
    assert db.balance(cid).balance_micro == 0 and db.ledger(cid) == []
    await p.notify(*payload)
    (entry,) = db.ledger(cid)
    assert entry.balance_after_micro == 4_010_000 and entry.topup_order_id == order.id
    await BalanceRepository(p.sessions).reverse(entry.id, "test reversal", "pytest")
    await p.notify(*payload)
    assert db.balance(cid).balance_micro == 0 and len(db.ledger(cid)) == 2
    async with p.sessions() as session:
        results = (
            await session.scalars(
                select(PaymentCallback.result).where(PaymentCallback.order_id == order.id)
            )
        ).all()
        assert sorted(results) == ["credited", "duplicate", "failed"]


async def test_click_scan_notify_cancel_race(service, db, monkeypatch):
    p, cid, _ = service
    order = await p.create(cid, None, "2.20")
    db.credit(cid, 123)
    await BalanceRepository(p.sessions).hold(uuid4().hex, cid, 123)
    first, second = await asyncio.gather(p.pay(order.id), p.pay(order.id))
    assert first == second and db.balance(cid).balance_micro == 123
    monkeypatch.setattr(payments, "utcnow", lambda: order.expires_at)
    await asyncio.gather(p.scan(), p.notify(*first), p.notify(*second), p.cancel(order.id))
    assert (await p.get(order.id)).status == "paid"
    assert len(db.ledger(cid)) == 2 and db.balance(cid).balance_micro == 2_200_123
    assert db.balance(cid).reserved_micro == 123
    with pytest.raises(GatewayError):
        await p.pay(order.id)


async def test_expiry_and_missing_notification(service, db, monkeypatch):
    p, cid, _ = service
    paid = await p.create(cid, None, "5")
    unpaid = await p.create(cid, None, "3")
    await p.pay(paid.id)
    monkeypatch.setattr(payments, "utcnow", lambda: paid.created_at + timedelta(minutes=1))
    await p.scan()
    assert db.balance(cid).balance_micro == 0
    monkeypatch.setattr(payments, "utcnow", lambda: paid.created_at + timedelta(seconds=62))
    await p.scan()
    assert db.balance(cid).balance_micro == 5_000_000
    assert (await p.get(unpaid.id)).status == "pending"
    monkeypatch.setattr(payments, "utcnow", lambda: unpaid.expires_at)
    with pytest.raises(GatewayError):
        await p.pay(unpaid.id)

    async def timeout(*args):
        raise TimeoutError

    with monkeypatch.context() as m:
        m.setattr(p.channel, "query", timeout)
        await p.scan()
        with pytest.raises(GatewayError) as error:
            await p.cancel(unpaid.id)
        assert error.value.status_code == 503
        assert (await p.get(unpaid.id)).status == "pending"
    await p.scan()
    assert (await p.get(unpaid.id)).status == "closed"


async def test_late_success_only_from_platform(service, db, caplog):
    p, cid, _ = service
    order = await p.create(cid, None, "3")
    assert (await p.cancel(order.id)).status == "closed"
    with pytest.raises(GatewayError):
        await p.pay(order.id)
    async with p.sessions.begin() as session:
        tx = await session.get(MockPaymentTransaction, order.id)
        tx.status, tx.paid_at = "paid", payments.utcnow()
        payload = p.channel.notification(tx)
    await p.notify(*payload)
    await p.notify(*payload)
    assert "late_payment" in caplog.text
    assert db.balance(cid).balance_micro == 3_000_000 and len(db.ledger(cid)) == 1
    assert (await p.get(order.id)).status == "paid"
