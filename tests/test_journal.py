"""Restart and disk-failure tests using real holds, usage and ledger transactions."""

import asyncio
import stat
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.core.billing import Settler
from app.core.journal import Pending, SettlementJournal, Usage
from app.db.repo import BalanceRepository
from tests.conftest import DEFAULT_TEST_BALANCE_MICRO, Db, make_settings
from tests.test_admission import await_until
from tests.test_billing import _usage_values


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "var" / "settlement_journal.jsonl"


def _settler(repo: BalanceRepository, path: Path, alerts: Mock) -> Settler:
    settings = make_settings(
        "http://localhost",
        "sqlite+aiosqlite:///",
        settlement_retry_window_seconds=0.01,
        settlement_retry_initial_delay_seconds=0.1,
    )
    return Settler(repo, alerts, settings.model_copy(update={"settlement_journal_path": path}))


def _pending(db: Db) -> Pending:
    key = db.issue_key()
    rid = f"req_{uuid.uuid4().hex}"
    assert db.balances(lambda b: b.hold(rid, key.customer_id, 500)).ok
    values = _usage_values(rid, key.customer_id, key.key_id)
    return Pending(charge_micro=474, usage=Usage.model_validate(values))


def test_restart_after_failed_write_to_db(db: Db, path: Path) -> None:
    record = _pending(db)
    rid, customer = record.usage.request_id, record.usage.customer_id
    alerts = Mock()

    async def run(repo: BalanceRepository) -> None:
        first = _settler(repo, path, alerts)
        await first.recover()
        with patch.object(repo, "settle", side_effect=ConnectionError):
            assert await first.settle(rid, customer, 474, record.usage.model_dump()) is None
        await first.aclose()  # exit before the first retry
        assert await asyncio.to_thread(SettlementJournal(path).load) == ({rid: record}, [])
        second = _settler(repo, path, alerts)
        await second.recover()
        assert await second.sweep(0) == 0
        await second.aclose()

    db.balances(run)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert SettlementJournal(path).load() == ({}, [])
    assert len(path.read_bytes().splitlines()) == 2
    assert [row.amount for row in db.records()] == [record.usage.amount]
    assert db.balance(customer).balance_micro == DEFAULT_TEST_BALANCE_MICRO - 474
    assert db.balance(customer).reserved_micro == 0
    assert db.verify() == []


def test_gateway_recovers_before_startup_sweep(db: Db, path: Path, gateway_factory) -> None:
    item = _pending(db)
    SettlementJournal(path).append(item)
    with patch.object(BalanceRepository, "settle", side_effect=ConnectionError) as attempt:
        gateway = gateway_factory(settlement_journal_path=path, settlement_retry_window_seconds=0)
        attempt.assert_awaited_once()
        assert db.balance(item.usage.customer_id).reserved_micro == 500
        assert gateway.server.call(gateway.proxy.settler.sweep(0)) == 0
    gateway.server.call(gateway.proxy.settler.recover())
    assert db.balance(item.usage.customer_id).reserved_micro == 0
    assert [row.request_id for row in db.records()] == [item.usage.request_id]
    assert db.verify() == []


def test_commit_without_done_replayed_repeatedly(db: Db, path: Path) -> None:
    record = _pending(db)
    SettlementJournal(path).append(record)
    alerts = Mock()

    async def run(repo: BalanceRepository) -> None:
        with patch.object(SettlementJournal, "append", side_effect=OSError):
            for _ in range(2):
                await _settler(repo, path, alerts).recover()
        await _settler(repo, path, alerts).recover()

    db.balances(run)
    assert [c.args[1]["operation"] for c in alerts.notify.call_args_list] == ["done", "done"]
    assert SettlementJournal(path).load() == ({}, [])
    assert len(db.records()) == 1
    assert [
        e.amount_micro for e in db.ledger(record.usage.customer_id) if e.entry_type == "charge"
    ] == [-474]
    assert db.verify() == []


def test_sweep_during_and_after_failed_replay(db: Db, path: Path) -> None:
    records = [_pending(db), _pending(db)]
    for item in records:
        SettlementJournal(path).append(item)
    alerts = Mock()

    async def run(repo: BalanceRepository) -> None:
        settler = _settler(repo, path, alerts)

        async def fail(*args: object) -> None:
            assert await settler.sweep(0) == 0  # also protects the second, not-yet-attempted ID
            raise ConnectionError

        with patch.object(repo, "settle", fail):
            await settler.recover()
            await asyncio.sleep(0)  # retry window exhausted
        assert not settler.in_flight
        assert await settler.sweep(0) == 0
        await settler.aclose()

    db.balances(run)
    assert [c.args[0] for c in alerts.notify.call_args_list].count("settlement_abandoned") == 2
    assert len(path.read_bytes().splitlines()) == 2
    assert all(db.balance(item.usage.customer_id).reserved_micro == 500 for item in records)
    assert db.records() == []


@pytest.mark.parametrize("fault", ["checksum", "partial", "missing_newline", "unreadable"])
def test_damaged_record_never_charges_or_releases(db: Db, path: Path, fault: str) -> None:
    item = _pending(db)
    journal = SettlementJournal(path)
    journal.append(item)
    line = path.read_bytes()
    if fault == "checksum":
        path.write_bytes(line.replace(b"474", b"475"))
    elif fault == "partial":
        path.write_bytes(line[:37])
    elif fault == "missing_newline":
        path.write_bytes(line[:-1])
    else:
        path.rename(path.with_suffix(".saved"))
        path.mkdir()
    if fault != "unreadable":
        valid = _pending(db)
        journal.append(valid)  # a torn tail must not absorb or invalidate later appends
    alerts = Mock()

    async def run(repo: BalanceRepository) -> None:
        settler = _settler(repo, path, alerts)
        await settler.recover()
        assert await settler.sweep(0) == 0

    db.balances(run)
    assert alerts.notify.call_args.args[0] == "settlement_journal_failed"
    assert db.balance(item.usage.customer_id).reserved_micro == 500
    assert [r.request_id for r in db.records()] == (
        [] if fault == "unreadable" else [valid.usage.request_id]
    )
    assert db.verify() == []


def test_unwritable_alert_and_still_retry_in_memory(db: Db, path: Path) -> None:
    item = _pending(db)
    path.mkdir(parents=True)
    alerts = Mock()

    async def run(repo: BalanceRepository) -> None:
        settings = make_settings(
            "http://localhost", db.url, settlement_retry_initial_delay_seconds=0.001
        )
        settler = Settler(
            repo, alerts, settings.model_copy(update={"settlement_journal_path": path})
        )
        with patch.object(repo, "settle", AsyncMock(side_effect=ConnectionError)):
            await settler.settle(
                item.usage.request_id, item.usage.customer_id, 474, item.usage.model_dump()
            )
        await await_until(lambda: not settler.in_flight, message="in-memory retry")
        await settler.aclose()

    db.balances(run)
    assert any(
        c.args[0] == "settlement_journal_failed" and c.args[1]["operation"] == "pending"
        for c in alerts.notify.call_args_list
    )
    assert len(db.records()) == 1
    assert db.balance(item.usage.customer_id).reserved_micro == 0
    assert db.verify() == []


def test_allowlist_drops_sensitive_extras(db: Db, path: Path) -> None:
    item = _pending(db)
    values = item.usage.model_dump()
    secret = uuid.uuid4().hex
    values.update(authorization=secret, messages=[secret], output=secret, body=secret)
    journal = SettlementJournal(path)
    journal.append(Pending(charge_micro=474, usage=Usage.model_validate(values)))
    assert secret not in path.read_text()
    assert journal.load() == ({item.usage.request_id: item}, [])


def test_misbound_replay_preserves_hold(db: Db, path: Path):
    item = _pending(db)
    owner = item.usage.customer_id
    item.usage.key_id = db.issue_key().key_id
    SettlementJournal(path).append(item)
    alerts = Mock()

    async def run(repo):
        settler = _settler(repo, path, alerts)
        await settler.recover()
        assert settler.pending_recovery(item.usage.request_id)
        assert await settler.sweep(0) == 0
        await settler.aclose()

    db.balances(run)
    assert alerts.notify.call_args.args[1]["operation"] == "owner_mismatch"
    assert db.balance(owner).reserved_micro == 500 and not db.records()
