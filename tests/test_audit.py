"""gwctl operations: one safe event in the same transaction as the change."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.core.keys import generate_key
from app.db.models import AuditEvent
from scripts.gwctl import build_parser, main_async
from tests.mt_seed import SELF


def test_operator_required(capsys):
    uid = str(uuid4())
    parser = build_parser()
    for command in (
        "customer create --name demo",
        f"customer disable {uid}",
        f"customer enable {uid}",
        f"key issue --customer {uid} --name demo --models *",
        f"key update {uid} --rpm 2",
        f"key revoke {uid}",
        f"balance credit --customer {uid} --amount 1 --reason demo",
        f"balance debit --customer {uid} --amount 1 --reason demo",
        f"ledger reverse {uid} --reason demo",
        f"topup create --customer {uid} --amount 1",
    ):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(command.split())
        assert exc.value.code == 2
        assert "--operator" in capsys.readouterr().err
    for invalid in (" ", generate_key().plaintext, "a\nb"):
        with pytest.raises(SystemExit):
            parser.parse_args(["customer", "create", "--name", "demo", "--operator", invalid])
        if invalid.strip():
            assert invalid not in capsys.readouterr().err


@pytest.fixture
def cli(db, capsys):
    def run(*args, code=0):
        assert (
            asyncio.run(main_async(["--tenant", "test-self", *args], database_url=db.url)) == code
        )
        return capsys.readouterr().out

    return run


def test_customer_key_events(cli):
    def write(*args):
        return cli(*args, "--operator", "alice")

    customer = write("customer", "create", "--name", "private-name").split()[2]
    write("customer", "disable", customer)
    write("customer", "enable", customer)
    output = write(
        "key", "issue", "--customer", customer, "--name", "private-key-name", "--models", "*"
    )
    key_id = output.split()[0]
    plaintext = output.splitlines()[-1]
    write("key", "update", key_id, "--rpm", "42")
    write("key", "revoke", key_id)
    raw = cli("audit", "list", "--operator", "alice")
    assert plaintext not in raw and "private" not in raw
    events = [json.loads(row) for row in raw.splitlines()]
    assert len(events) == 6
    assert {e["action"] for e in events} == {
        "customer.create",
        "customer.disable",
        "customer.enable",
        "key.issue",
        "key.update",
        "key.revoke",
    }
    assert all(e["result"] == "success" for e in events)
    keys = cli("audit", "list", "--object-type", "key", "--object-id", key_id)
    assert len(keys.splitlines()) == 3
    assert cli("audit", "list", "--object-type", "customer", "--object-id", key_id) == ""
    assert cli("audit", "list", "--operator", "bob") == ""


def test_manual_ledger_audit(cli, db):
    customer = str(db.create_customer(balance_micro=0))
    args = ["--operator", "ops", "--reason", "private-note"]
    credit = cli("balance", "credit", "--customer", customer, "--amount", "2", *args).split()[0]
    cli("balance", "debit", "--customer", customer, "--amount", "1", *args)
    cli("ledger", "reverse", credit, *args)
    cli("ledger", "reverse", credit, *args, code=1)
    raw = cli("audit", "list")
    assert len(raw.splitlines()) == 3 and "private-note" not in raw
    changes = {e["action"]: e["details"] for e in map(json.loads, raw.splitlines())}
    assert changes["balance.credit"]["amount_micro"] == 2_000_000
    assert changes["balance.debit"]["amount_micro"] == -1_000_000
    assert changes["ledger.reverse"]["reverses_entry_id"] == credit


def test_audit_failure_rolls_back_business_write(db, cli):
    customer = db.create_customer(balance_micro=0)

    def fail(*_):
        raise RuntimeError("audit unavailable")

    event.listen(AuditEvent, "before_insert", fail)
    try:
        with pytest.raises(RuntimeError, match="audit unavailable"):
            db.credit(customer, 1)
    finally:
        event.remove(AuditEvent, "before_insert", fail)
    assert db.balance(customer).balance_micro == 0
    assert db.ledger(customer) == []
    assert cli("audit", "list") == ""


def test_beijing_day_filter(db, cli):
    async def seed(repo):
        async with repo._sessions.begin() as session:
            for day in (30, 31):
                session.add(
                    AuditEvent(
                        identity_scope=str(SELF),
                        created_at=datetime(2026, 12, day, 16, tzinfo=UTC),
                        operator="ops",
                        action="customer.enable",
                        object_type="customer",
                        object_id=str(uuid4()),
                    )
                )

    db.run(seed)
    day = "2026-12-31"
    raw = cli("audit", "list", "--from", day, "--to", day)
    assert json.loads(raw)["created_at"] == "2026-12-31T00:00:00+08:00"
