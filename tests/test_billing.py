"""Stage 4: holds, settlement, 402, ledger, concurrency (STAGE-4-TASKS.md "必须有的测试").

Expected amounts are restated here independently of app code:
- hold  = request body characters x 2 (input price) + max_tokens x 8 (output price), rounded up,
  in micro-yuan (yuan per million tokens == micro-yuan per token);
- charge = the stage 3 amount rounded half up to whole micro-yuan.
"""

import asyncio
import json
import uuid
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text, update

from app.config import ModelConfig
from app.core import proxy
from app.core.billing import hold_amount_micro, prepare_request, to_micro
from app.db.models import HOLD_HELD, LEDGER_CHARGE, CustomerBalance
from app.db.repo import BalanceRepository, LedgerError
from tests.conftest import (
    DEFAULT_TEST_BALANCE_MICRO,
    TEST_PRICES,
    AccessLogs,
    Db,
    FakeUpstream,
    Gateway,
    chat_body,
)
from tests.test_admission import _read_stream, await_until, wait_until
from tests.test_proxy import assert_openai_error

URL = "/v1/chat/completions"
ROUTE = ModelConfig(id="m", upstream_url="http://u", **TEST_PRICES)
# chat_body() non-stream: prompt 37, completion 50 (fixtures) -> 37 x 2 + 50 x 8 = 474 micro-yuan.
NONSTREAM_CHARGE = 474


def expected_hold(sent_body: bytes, max_tokens: int = 2048) -> int:
    return len(sent_body.decode()) * 2 + max_tokens * 8


def raw_body(**fields: object) -> bytes:
    return json.dumps(chat_body(**fields), ensure_ascii=False, separators=(",", ":")).encode()


def post_raw(client: httpx.Client, body: bytes) -> httpx.Response:
    return client.post(URL, content=body, headers={"Content-Type": "application/json"})


# --- pure functions ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("yuan", "micro"),
    [
        ("0", 0),
        ("0.00038768", 388),  # the stage 3 measured example
        ("0.0000005", 1),  # exactly half a micro-yuan rounds up
        ("0.00000049", 0),
        ("0.00000150", 2),
        ("10000000.00000000", 10_000_000_000_000),
    ],
)
def test_to_micro_rounds_half_up_once(yuan: str, micro: int) -> None:
    assert to_micro(Decimal(yuan)) == micro


def test_prepare_inserts_max_tokens_keeping_every_other_byte() -> None:
    body = b'  {"model":"m", "messages":[{"role":"user","content":"\\u4f60\\u597d"}],"x":1.50}'
    prepared = prepare_request(body, json.loads(body), ROUTE, None)
    assert prepared.body == b'  {"max_tokens":2048,' + body[3:]
    assert prepared.injected_max_tokens and prepared.hold_tokens_out == 2048
    assert json.loads(prepared.body)["max_tokens"] == 2048


@pytest.mark.parametrize(
    ("extra", "hold_out", "untouched"),
    [
        ({"max_tokens": 100}, 100, True),
        ({"max_tokens": 393216}, 393216, True),
        ({"max_tokens": -1}, 2048, True),  # upstream rejects it; hold uses the default
        ({"max_tokens": "many"}, 2048, True),
        ({"max_tokens": True}, 2048, True),
        ({"max_tokens": 100, "max_completion_tokens": 3000}, 3000, True),
        ({"max_tokens": 5000, "max_completion_tokens": 3000}, 5000, True),
    ],
)
def test_prepare_existing_max_tokens(extra: dict, hold_out: int, untouched: bool) -> None:
    body = raw_body(**extra)
    prepared = prepare_request(body, json.loads(body), ROUTE, None)
    assert prepared.hold_tokens_out == hold_out
    assert (prepared.body == body) is untouched and not prepared.injected_max_tokens


def test_prepare_null_and_model_rewrite_reserialize() -> None:
    body = raw_body(max_tokens=None)
    prepared = prepare_request(body, json.loads(body), ROUTE, None)
    assert json.loads(prepared.body)["max_tokens"] == 2048 and prepared.injected_max_tokens
    body = raw_body(model="public")
    prepared = prepare_request(body, json.loads(body), ROUTE, "upstream-name")
    sent = json.loads(prepared.body)
    assert sent["model"] == "upstream-name" and sent["max_tokens"] == 2048
    only_max_completion = raw_body(max_completion_tokens=4096)
    prepared = prepare_request(only_max_completion, json.loads(only_max_completion), ROUTE, None)
    assert prepared.injected_max_tokens and prepared.hold_tokens_out == 4096


def test_hold_amount() -> None:
    body = "你好ab".encode()  # 4 characters, not 8 bytes
    assert hold_amount_micro(body, 10, ROUTE) == 4 * 2 + 10 * 8
    cheap = ModelConfig(
        id="c", upstream_url="u", **{**TEST_PRICES, "price_input": "0.04", "price_output": "0"}
    )
    assert hold_amount_micro(b"abc", 0, cheap) == 1  # 0.12 micro-yuan, rounded up


@pytest.mark.parametrize("price", ["0.001", "2.125"])
def test_prices_with_more_than_two_decimals_rejected(price: str) -> None:
    with pytest.raises(ValueError, match="2 decimal"):
        ModelConfig(id="x", upstream_url="u", **{**TEST_PRICES, "price_input": price})
    assert ModelConfig(id="x", upstream_url="u", **{**TEST_PRICES, "price_input": "2.50"})


# --- settlement end to end ---------------------------------------------------------------------


def test_settlement_charges_once_and_logs(
    gateway: Gateway, db: Db, access_logs: AccessLogs
) -> None:
    body = raw_body()
    with gateway.client() as client:
        response = post_raw(client, body)
    assert response.status_code == 200
    _, log = access_logs.wait(response.headers["x-request-id"])
    hold = expected_hold(b'{"max_tokens":2048,' + body[1:])
    assert log["hold_micro"] == hold
    assert log["charged_micro"] == NONSTREAM_CHARGE
    assert log["balance_after_micro"] == DEFAULT_TEST_BALANCE_MICRO - NONSTREAM_CHARGE

    customer = gateway.key.customer_id
    balance = db.balance(customer)
    assert balance.balance_micro == DEFAULT_TEST_BALANCE_MICRO - NONSTREAM_CHARGE
    assert balance.reserved_micro == 0
    charges = [e for e in db.ledger(customer) if e.entry_type == LEDGER_CHARGE]
    assert len(charges) == 1
    [charge] = charges
    assert charge.amount_micro == -NONSTREAM_CHARGE
    assert charge.request_id == response.headers["x-request-id"]
    assert charge.balance_after_micro == balance.balance_micro
    [record] = db.wait_records(1)
    assert to_micro(record.amount) == NONSTREAM_CHARGE


@pytest.mark.parametrize(
    ("model", "status"),
    [("fake-err_403_openai", 503), ("fake-unreachable", 502), ("fake-err_429_spring", 429)],
)
def test_zero_amount_writes_no_charge_and_releases_hold(
    model: str, status: int, gateway: Gateway, db: Db
) -> None:
    with gateway.client() as client:
        assert client.post(URL, json=chat_body(model=model)).status_code == status
    db.wait_records(1)
    customer = gateway.key.customer_id
    assert [e.entry_type for e in db.ledger(customer)] == ["credit"]
    balance = db.balance(customer)
    assert (balance.balance_micro, balance.reserved_micro) == (DEFAULT_TEST_BALANCE_MICRO, 0)


def test_gateway_exception_releases_hold(
    gateway: Gateway, db: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> bytes:
        raise RuntimeError("bug")

    monkeypatch.setattr(proxy, "rewrite_body", boom)
    with gateway.client() as client:
        assert client.post(URL, json=chat_body()).status_code == 500
    db.wait_records(1)
    assert db.balance(gateway.key.customer_id).reserved_micro == 0


# --- 402 ---------------------------------------------------------------------------------------


def test_insufficient_balance_is_402_not_forwarded_not_recorded(
    gateway: Gateway, db: Db, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    body = raw_body()
    hold = expected_hold(b'{"max_tokens":2048,' + body[1:])
    customer = db.create_customer(balance_micro=hold - 1)
    key = db.issue_key(customer_id=customer)
    with gateway.client(key.plaintext) as client:
        response = post_raw(client, body)
    error = assert_openai_error(response, 402)
    assert error["code"] == "insufficient_quota" and error["type"] == "insufficient_quota"
    assert fake_upstream.state.requests == []
    assert db.records() == []
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["available_micro"] == hold - 1 and log["hold_micro"] == hold
    assert log["gate_outcome"] is None
    assert db.balance(customer).reserved_micro == 0

    # Exactly enough passes.
    db.credit(customer, 1)
    with gateway.client(key.plaintext) as client:
        assert post_raw(client, body).status_code == 200


def test_large_max_tokens_needs_balance(gateway: Gateway, db: Db) -> None:
    customer = db.create_customer(balance_micro=3_000_000)  # 3 yuan
    key = db.issue_key(customer_id=customer)
    with gateway.client(key.plaintext) as client:
        # 393216 x 8 = 3,145,728 micro-yuan of output alone.
        refused = client.post(URL, json=chat_body(max_tokens=393216))
        assert assert_openai_error(refused, 402)["code"] == "insufficient_quota"
        assert client.post(URL, json=chat_body(max_tokens=1000)).status_code == 200


def test_actual_cost_above_hold_goes_negative_then_402(
    gateway: Gateway, db: Db, access_logs: AccessLogs
) -> None:
    # max_tokens=1 makes the hold tiny; the fake upstream still answers 50 completion tokens.
    body = raw_body(max_tokens=1)
    hold = expected_hold(body, max_tokens=1)
    assert hold < NONSTREAM_CHARGE
    customer = db.create_customer(balance_micro=hold)
    key = db.issue_key(customer_id=customer)
    with gateway.client(key.plaintext) as client:
        response = post_raw(client, body)
        assert response.status_code == 200
        _, log = access_logs.wait(response.headers["x-request-id"])
        assert log["charged_micro"] == NONSTREAM_CHARGE  # charged in full
        assert db.balance(customer).balance_micro == hold - NONSTREAM_CHARGE < 0
        assert assert_openai_error(post_raw(client, body), 402)["code"] == "insufficient_quota"


# --- concurrency (PostgreSQL) ------------------------------------------------------------------


def _postgres_only(db: Db) -> None:
    if not db.url.startswith("postgresql"):
        pytest.skip("concurrency guarantees are tested on PostgreSQL (set TEST_DATABASE_URL)")


async def test_concurrent_holds_never_exceed_balance(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    """Many keys of one customer at once; the balance covers exactly 5 holds."""
    _postgres_only(db)
    gateway = gateway_factory(gate_default_concurrency=40)
    model = "fake-hold_stream"
    body = raw_body(model=model, stream=True)
    hold = expected_hold(b'{"max_tokens":2048,' + body[1:])
    customer = db.create_customer(balance_micro=5 * hold)
    keys = [db.issue_key(customer_id=customer) for _ in range(4)]

    async def one(i: int) -> int:
        async with gateway.async_client(keys[i % 4].plaintext) as client:
            req = client.build_request(
                "POST", URL, content=body, headers={"Content-Type": "application/json"}
            )
            response = await client.send(req, stream=True)
            try:
                await response.aread()
            finally:
                await response.aclose()
            return response.status_code

    tasks = [asyncio.create_task(one(i)) for i in range(20)]
    await await_until(lambda: len(fake_upstream.state.requests) == 5, message="5 admitted")
    await asyncio.sleep(0.3)  # nobody else may get through while the 5 hold their money
    assert len(fake_upstream.state.requests) == 5
    for _ in range(5):
        fake_upstream.state.hold.release()
    statuses = await asyncio.gather(*tasks)
    assert sorted(statuses) == [200] * 5 + [402] * 15

    records = await asyncio.to_thread(db.wait_records, 5)
    charged = sum(to_micro(r.amount) for r in records)
    balance = await asyncio.to_thread(db.balance, customer)
    assert balance.reserved_micro == 0
    assert balance.balance_micro == 5 * hold - charged
    assert await asyncio.to_thread(db.verify) == []


async def test_no_overcharge_no_missed_charge_under_load(
    gateway_factory, db: Db, monkeypatch
) -> None:
    """200 concurrent quick requests from 5 keys; the money runs out halfway."""
    _postgres_only(db)
    gateway = gateway_factory(gate_default_concurrency=32)
    body = raw_body()
    hold = expected_hold(b'{"max_tokens":2048,' + body[1:])
    initial = 100 * hold
    customer = db.create_customer(balance_micro=initial)
    keys = [db.issue_key(customer_id=customer) for _ in range(5)]
    # One real charge is far smaller than its hold. Synchronize the first 101
    # committed attempts before serving the fake responses: otherwise a fast
    # completion can release enough money for every request to pass. Keep the
    # remaining attempts racing with settlement; never simulate a DB result.
    barrier = asyncio.Event()
    attempts = 0
    original_hold = gateway.proxy.settler.hold

    async def synchronized_hold(*args):
        nonlocal attempts
        result = await original_hold(*args)
        attempts += 1
        if attempts == 101:
            barrier.set()
        async with asyncio.timeout(15):
            await barrier.wait()
        return result

    monkeypatch.setattr(gateway.proxy.settler, "hold", synchronized_hold)
    clients = [gateway.async_client(k.plaintext) for k in keys]
    try:
        responses = await asyncio.gather(
            *(
                clients[i % 5].post(URL, content=body, headers={"Content-Type": "application/json"})
                for i in range(200)
            )
        )
    finally:
        await asyncio.gather(*(c.aclose() for c in clients))
    ok = sum(r.status_code == 200 for r in responses)
    refused = sum(r.status_code == 402 for r in responses)
    assert attempts == 200
    assert ok + refused == 200 and ok >= 100 and refused > 0
    records = await asyncio.to_thread(db.wait_records, ok, 15)
    assert len(records) == ok  # every admitted request recorded...
    charges = [
        e for e in await asyncio.to_thread(db.ledger, customer) if e.entry_type == LEDGER_CHARGE
    ]
    assert len(charges) == ok  # ...and charged exactly once
    assert all(e.amount_micro == -NONSTREAM_CHARGE for e in charges)
    balance = await asyncio.to_thread(db.balance, customer)
    assert balance.balance_micro == initial - ok * NONSTREAM_CHARGE >= 0
    assert balance.reserved_micro == 0
    assert await asyncio.to_thread(db.verify) == []


# --- every path settles; 100 disconnects -------------------------------------------------------


async def test_100_disconnects_settle_and_release(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=4)

    async def leave() -> None:
        async with (
            gateway.async_client() as client,
            client.stream("POST", URL, json=chat_body(model="fake-slow_stream", stream=True)) as r,
        ):
            async for _ in r.aiter_raw():
                break

    for _ in range(10):
        await asyncio.gather(*(leave() for _ in range(10)))
    records = await asyncio.to_thread(db.wait_records, 100, 15)
    assert len(records) == 100
    await asyncio.to_thread(gateway.wait_idle, "fake-slow_stream")
    customer = gateway.key.customer_id
    await await_until(lambda: not gateway.proxy.settler.in_flight, message="all settled")
    balance = await asyncio.to_thread(db.balance, customer)
    charged = sum(to_micro(r.amount) for r in records)
    assert balance.reserved_micro == 0
    assert balance.balance_micro == DEFAULT_TEST_BALANCE_MICRO - charged
    charges = [e for e in await asyncio.to_thread(db.ledger, customer) if e.entry_type == "charge"]
    assert len(charges) == sum(1 for r in records if to_micro(r.amount) > 0)


async def test_queue_timeout_and_revocation_release_holds(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=1, queue_timeout_seconds=0.3)
    model = "fake-hold_stream"
    victim = db.issue_key(customer_id=gateway.key.customer_id)
    async with gateway.async_client() as client, gateway.async_client(victim.plaintext) as vc:
        holder = asyncio.create_task(_read_stream(client, model))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        assert (await client.post(URL, json=chat_body(model=model))).status_code == 429
        gateway.proxy.settings.queue_timeout_seconds = 10
        queued = asyncio.create_task(vc.post(URL, json=chat_body(model=model)))
        await await_until(lambda: gateway.gate_stats(model).waiting == 1, message="queued")
        await asyncio.to_thread(db.revoke, victim.key_id)
        fake_upstream.state.hold.release()
        assert (await queued).status_code == 401
        await holder
    await asyncio.to_thread(db.wait_records, 3)
    await await_until(lambda: not gateway.proxy.settler.in_flight, message="all settled")
    balance = await asyncio.to_thread(db.balance, gateway.key.customer_id)
    assert balance.reserved_micro == 0
    charges = [
        e
        for e in await asyncio.to_thread(db.ledger, gateway.key.customer_id)
        if e.entry_type == LEDGER_CHARGE
    ]
    assert len(charges) == 1  # only the request that ran


# --- idempotency, retries, sweeper -------------------------------------------------------------


def _usage_values(request_id: str, customer: uuid.UUID, key_id: uuid.UUID) -> dict:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    zero = Decimal("0")
    return {
        "request_id": request_id,
        "upstream_request_id": None,
        "customer_id": customer,
        "key_id": key_id,
        "model": "m",
        "upstream_model_reported": None,
        "stream": False,
        "started_at": now,
        "finished_at": now,
        "outcome": "completed",
        "prompt_tokens": 37,
        "cached_tokens": 0,
        "completion_tokens": 50,
        "reasoning_tokens": None,
        "usage_source": "upstream",
        "price_input": Decimal("2"),
        "price_cached": Decimal("0.04"),
        "price_output": Decimal("8"),
        "amount": Decimal("0.000474"),
        "cost_input": zero,
        "cost_cached": zero,
        "cost_output": zero,
        "cost_amount": zero,
        "needs_reconcile": False,
    }


def test_settle_is_idempotent(db: Db) -> None:
    key = db.issue_key()
    rid = f"req_{uuid.uuid4().hex}"
    values = _usage_values(rid, key.customer_id, key.key_id)

    async def run(b: BalanceRepository) -> tuple:
        held = await b.hold(rid, key.customer_id, 20_000)
        first = await b.settle(rid, key.customer_id, 474, values)
        second = await b.settle(rid, key.customer_id, 474, values)
        return held, first, second

    held, first, second = db.balances(run)
    assert held.ok and first.charged_micro == 474 and not first.already_settled
    assert second.already_settled
    assert [e.amount_micro for e in db.ledger(key.customer_id) if e.entry_type == "charge"] == [
        -474
    ]
    balance = db.balance(key.customer_id)
    assert (balance.balance_micro, balance.reserved_micro) == (DEFAULT_TEST_BALANCE_MICRO - 474, 0)


def test_failed_settlement_is_retried_once_successfully(
    gateway_factory, db: Db, access_logs: AccessLogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = gateway_factory(settlement_retry_initial_delay_seconds=0.05)
    original = BalanceRepository.settle
    failures = {"left": 2}

    async def flaky(self: BalanceRepository, *args: object) -> object:
        if failures["left"]:
            failures["left"] -= 1
            raise ConnectionError("database blip")
        return await original(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(BalanceRepository, "settle", flaky)
    with gateway.client() as client:
        assert client.post(URL, json=chat_body()).status_code == 200
    db.wait_records(1)
    wait_until(lambda: not gateway.proxy.settler.in_flight, message="retry finished")
    messages = [r.getMessage() for r in access_logs._caplog.records if r.name == "gateway.billing"]
    assert messages.count("settlement_failed") == 1
    assert "settlement_retry_succeeded" in messages
    journal = gateway.settings.settlement_journal_path.read_text()
    assert len(journal.splitlines()) == 2
    assert gateway.gateway_key not in journal and gateway.upstream_key not in journal
    assert chat_body()["messages"][0]["content"] not in journal
    charges = [e for e in db.ledger(gateway.key.customer_id) if e.entry_type == "charge"]
    assert [e.amount_micro for e in charges] == [-NONSTREAM_CHARGE]
    assert db.balance(gateway.key.customer_id).reserved_micro == 0


def test_abandoned_settlement_stays_frozen_but_orphan_is_swept(
    gateway_factory, db: Db, access_logs: AccessLogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = gateway_factory(
        settlement_retry_initial_delay_seconds=0.05, settlement_retry_window_seconds=0.2
    )

    async def fail(self: BalanceRepository, *args: object) -> None:
        raise ConnectionError("database down")

    monkeypatch.setattr(BalanceRepository, "settle", fail)
    with gateway.client() as client:
        assert client.post(URL, json=chat_body()).status_code == 200
    settler = gateway.proxy.settler
    wait_until(lambda: not settler.in_flight, message="retries given up")
    messages = [r.getMessage() for r in access_logs._caplog.records if r.name == "gateway.billing"]
    assert "settlement_abandoned" in messages
    customer = gateway.key.customer_id
    reserved = db.balance(customer).reserved_micro
    assert reserved > 0
    orphan = f"req_{uuid.uuid4().hex}"
    assert db.balances(lambda b: b.hold(orphan, customer, 11)).ok
    assert gateway.server.call(settler.sweep(older_than_seconds=0)) == 1
    balance = db.balance(customer)
    assert (balance.balance_micro, balance.reserved_micro) == (DEFAULT_TEST_BALANCE_MICRO, reserved)
    assert gateway.server.call(settler.sweep(older_than_seconds=0)) == 0


def test_startup_releases_stale_holds(gateway_factory, db: Db) -> None:
    key = db.issue_key()
    rid = f"req_{uuid.uuid4().hex}"
    assert db.balances(lambda b: b.hold(rid, key.customer_id, 5_000)).ok
    assert db.balance(key.customer_id).reserved_micro == 5_000
    gateway_factory()  # a (re)started gateway: nothing of ours is in flight
    held = db.balances(lambda b: b.held_holds())
    assert all(h.request_id != rid for h in held)
    assert db.balance(key.customer_id).reserved_micro == 0


def test_sweeper_skips_requests_in_flight(gateway: Gateway, db: Db) -> None:
    settler = gateway.proxy.settler
    key = db.issue_key()
    ours, orphan = f"req_{uuid.uuid4().hex}", f"req_{uuid.uuid4().hex}"
    assert gateway.server.call(settler.hold(ours, key.customer_id, 7)).ok
    assert db.balances(lambda b: b.hold(orphan, key.customer_id, 11)).ok
    assert gateway.server.call(settler.sweep(0)) == 1  # only the orphan
    held = {h.request_id: h.status for h in db.balances(lambda b: b.held_holds())}
    assert held == {ours: HOLD_HELD}
    gateway.server.call(_release(settler, ours))


async def _release(settler, request_id: str) -> None:  # noqa: ANN001
    settler.forget(request_id)
    await settler.sweep(0)


# --- ledger ------------------------------------------------------------------------------------


def test_ledger_is_append_only_on_postgres(db: Db) -> None:
    _postgres_only(db)
    key = db.issue_key()

    async def tamper(b: BalanceRepository, statement: str) -> None:
        async with b._sessions.begin() as session:
            await session.execute(text(statement), {"c": key.customer_id})

    for statement in (
        "UPDATE ledger_entries SET amount_micro = 1 WHERE customer_id = :c",
        "DELETE FROM ledger_entries WHERE customer_id = :c",
    ):
        with pytest.raises(Exception, match="append-only"):
            db.balances(lambda b, s=statement: tamper(b, s))
    assert len(db.ledger(key.customer_id)) == 1


def test_reversal_once_and_never_of_a_reversal(db: Db) -> None:
    customer = db.create_customer(balance_micro=0)
    credit = db.balances(lambda b: b.adjust(customer, 5_000_000, "offline transfer", "alice"))
    reversal = db.balances(lambda b: b.reverse(credit.id, "wrong customer", "alice"))
    assert reversal.amount_micro == -5_000_000 and reversal.reverses_entry_id == credit.id
    assert db.balance(customer).balance_micro == 0
    with pytest.raises(LedgerError, match="already been reversed"):
        db.balances(lambda b: b.reverse(credit.id, "again", "alice"))
    with pytest.raises(LedgerError, match="cannot be reversed"):
        db.balances(lambda b: b.reverse(reversal.id, "undo", "alice"))
    assert [e.entry_type for e in db.ledger(customer)] == ["credit", "reversal"]


# --- gwctl balance / ledger --------------------------------------------------------------------


def _gwctl(db: Db, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    from scripts.gwctl import main_async

    try:
        code = asyncio.run(main_async(list(argv), database_url=db.url))
    except SystemExit as exc:  # argparse rejects the arguments
        code = int(exc.code or 0)
    out = capsys.readouterr()
    return code, out.out + out.err


def test_gwctl_balance_and_ledger(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    customer = str(db.create_customer(balance_micro=0))
    who = ["--reason", "offline transfer #7", "--operator", "alice"]
    code, out = _gwctl(
        db, capsys, "balance", "credit", "--customer", customer, "--amount", "12.5", *who
    )
    assert code == 0 and "credit" in out and "12.500000" in out
    code, out = _gwctl(
        db, capsys, "balance", "debit", "--customer", customer, "--amount", "0.000001", *who
    )
    assert code == 0 and "-0.000001" in out
    code, out = _gwctl(db, capsys, "balance", "show", "--customer", customer)
    assert "balance    12.499999 yuan" in out and "available  12.499999 yuan" in out

    code, out = _gwctl(db, capsys, "ledger", "list", "--customer", customer)
    lines = out.strip().splitlines()
    assert len(lines) == 2 and "operator=alice" in lines[0]
    credit_id = lines[0].split()[0]
    code, out = _gwctl(
        db, capsys, "ledger", "reverse", credit_id, "--reason", "mistake", "--operator", "bob"
    )
    assert code == 0 and "reversal" in out and f"reverses={credit_id}" in out
    code, out = _gwctl(
        db, capsys, "ledger", "reverse", credit_id, "--reason", "again", "--operator", "bob"
    )
    assert code == 1 and "already been reversed" in out
    assert db.balance(uuid.UUID(customer)).balance_micro == -1

    code, out = _gwctl(db, capsys, "balance", "verify")
    assert code == 0 and "balances consistent" in out


@pytest.mark.parametrize("amount", ["-1", "0", "1.0000001", "abc", "NaN", "Infinity", "1e-7"])
def test_gwctl_rejects_bad_amounts(amount: str, db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    customer = str(db.create_customer(balance_micro=0))
    code, out = _gwctl(
        db, capsys, "balance", "credit", "--customer", customer, "--amount", amount,
        "--reason", "r", "--operator", "o",
    )  # fmt: skip
    assert code == 2 and "amount" in out
    assert db.ledger(uuid.UUID(customer)) == []


def test_gwctl_requires_reason_and_operator(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    customer = str(db.create_customer(balance_micro=0))
    base = ["balance", "credit", "--customer", customer, "--amount", "1"]
    assert _gwctl(db, capsys, *base, "--operator", "o")[0] == 2
    assert _gwctl(db, capsys, *base, "--reason", " ", "--operator", "o")[0] == 2


def test_verify_detects_tampering(db: Db, capsys: pytest.CaptureFixture[str]) -> None:
    customer = db.create_customer(balance_micro=1_000)
    db.balances(lambda b: _set_balance(b, customer, 999))
    code, out = _gwctl(db, capsys, "balance", "verify")
    assert code == 1 and "MISMATCH" in out and "ledger_sum=1000" in out
    # Put it back so the per-test verify in the db fixture passes.
    db.balances(lambda b: _set_balance(b, customer, 1_000))


async def _set_balance(b: BalanceRepository, customer: uuid.UUID, micro: int) -> None:
    async with b._sessions.begin() as session:
        await session.execute(
            update(CustomerBalance)
            .where(CustomerBalance.customer_id == customer)
            .values(balance_micro=micro)
        )
