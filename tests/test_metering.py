"""Usage records end to end (STAGE-3-TASKS.md T3.3): exactly one record per request that reached
the gate, with the amounts of the decision table, on every path."""

import asyncio
import logging
from decimal import Decimal

import httpx
import pytest

from app.core import proxy
from app.db.repo import BalanceRepository
from tests.conftest import (
    DEFAULT_TEST_BALANCE_MICRO,
    PROMPT_TEXT,
    AccessLogs,
    Db,
    FakeUpstream,
    Gateway,
    chat_body,
)
from tests.fixtures import upstream as fx
from tests.test_admission import _read_stream, await_until, wait_until
from tests.test_proxy import assert_openai_error

URL = "/v1/chat/completions"
D0 = Decimal("0")

# Estimates for chat_body() (STAGE-3 coefficients 0.5 / 0.25, rounded down), counted by hand:
# prompt "请记住这句提示词：蓝色海豚-7429" = 13 CJK + 5 other -> 7.75 -> 7
# output: reasoning 我们需要/考虑用户/的问候 (11 CJK) + content 你好/，很高兴/见到你 (9 CJK) -> 10
EST_PROMPT = 7
EST_OUTPUT = 10


def amount(prompt: int, cached: int, completion: int) -> Decimal:
    """Independent restatement of the STAGE-3 formula with the configured prices."""
    raw = (Decimal(prompt - cached) * 2 + Decimal(cached) * Decimal("0.04") + completion * 8) / (
        Decimal(1_000_000)
    )
    return raw.quantize(Decimal("0.00000001"))


def only_record(db: Db, request_id: str | None = None) -> object:
    records = db.wait_records(1)
    assert len(records) == 1, records
    if request_id is not None:
        assert records[0].request_id == request_id
    return records[0]


def _check_prices(record) -> None:  # noqa: ANN001
    assert (record.price_input, record.price_cached, record.price_output) == (
        Decimal("2"),
        Decimal("0.04"),
        Decimal("8"),
    )
    assert (record.cost_input, record.cost_cached, record.cost_output) == (
        Decimal("2"),
        Decimal("0.04"),
        Decimal("8"),
    )


# --- completed ---------------------------------------------------------------------------------


def test_nonstream_completed(gateway: Gateway, db: Db) -> None:
    with gateway.client() as client:
        response = client.post(URL, json=chat_body())
    assert response.status_code == 200
    r = only_record(db, response.headers["x-request-id"])
    assert r.outcome == "completed" and r.usage_source == "upstream" and not r.stream
    assert (r.prompt_tokens, r.cached_tokens, r.completion_tokens, r.reasoning_tokens) == (
        37,
        0,
        50,
        30,
    )
    assert r.amount == r.cost_amount == amount(37, 0, 50) == Decimal("0.000474")
    assert r.needs_reconcile is False
    assert r.upstream_request_id == fx.UPSTREAM_X_REQUEST_ID  # raw upstream x-request-id
    assert r.model == "deepseek-v4.1-flash" and r.upstream_model_reported == fx.MODEL
    assert r.customer_id == gateway.key.customer_id and r.key_id == gateway.key.key_id
    assert r.started_at <= r.finished_at
    _check_prices(r)


@pytest.mark.parametrize("name", fx.CAPTURED_STREAMS + fx.CAPTURED_NONSTREAMS)
def test_captures_recorded_with_last_usage(name: str, gateway: Gateway, db: Db) -> None:
    stream = name in fx.CAPTURED_STREAMS
    with gateway.client() as client:
        response = client.post(URL, json=chat_body(model=f"fake-{name}", stream=stream))
    assert response.status_code == 200
    cap = fx.CAPTURES[name]
    r = only_record(db)
    u = cap.usage
    # Last usage, never a sum (A/B carry usage in every chunk; D only in the last one).
    assert (r.prompt_tokens, r.cached_tokens, r.completion_tokens, r.reasoning_tokens) == (
        u["prompt_tokens"],
        u["cached_tokens"],
        u["completion_tokens"],
        u["reasoning_tokens"],
    )
    # Thinking is inside completion_tokens: charged once.
    assert r.amount == amount(u["prompt_tokens"], u["cached_tokens"], u["completion_tokens"])
    assert r.usage_source == "upstream" and r.outcome == "completed"
    assert r.upstream_request_id == cap.header_request_id
    assert r.upstream_model_reported == cap.model


@pytest.mark.parametrize("stream", [False, True])
def test_completed_without_usage_is_estimated(
    stream: bool, gateway: Gateway, db: Db, access_logs: AccessLogs
) -> None:
    model = "fake-no_usage_stream" if stream else "fake-no_usage_nonstream"
    with gateway.client() as client:
        response = client.post(URL, json=chat_body(model=model, stream=stream))
    assert response.status_code == 200
    r = only_record(db)
    assert r.outcome == "completed" and r.usage_source == "estimated"
    assert (r.prompt_tokens, r.cached_tokens, r.completion_tokens) == (EST_PROMPT, 0, EST_OUTPUT)
    assert r.reasoning_tokens is None
    assert r.amount == amount(EST_PROMPT, 0, EST_OUTPUT) == Decimal("0.000094")
    assert r.needs_reconcile is True
    errors = [rec for rec in access_logs._caplog.records if rec.levelname == "ERROR"]
    assert any(rec.getMessage() == "usage_missing_estimated" for rec in errors)


# --- client disconnects ------------------------------------------------------------------------


async def _leave_after_first_event(gateway: Gateway, model: str) -> None:
    async with (
        gateway.async_client() as client,
        client.stream("POST", URL, json=chat_body(model=model, stream=True)) as response,
    ):
        async for _ in response.aiter_raw():
            break


async def test_disconnect_mid_stream_with_usage_seen(
    gateway: Gateway, db: Db, fake_upstream: FakeUpstream
) -> None:
    await _leave_after_first_event(gateway, "fake-slow_stream")
    await await_until(lambda: fake_upstream.state.cancelled.is_set(), message="upstream cancel")
    r = (await asyncio.to_thread(db.wait_records, 1))[0]
    assert r.outcome == "client_disconnected" and r.stream
    # Shape 1: the cumulative usage seen so far is real usage (D-032): charged, reconciled.
    assert r.usage_source == "upstream" and r.prompt_tokens == fx.PROMPT_TOKENS
    assert 1 <= r.completion_tokens < 200
    assert r.amount == amount(r.prompt_tokens, r.cached_tokens, r.completion_tokens) > D0
    assert r.needs_reconcile is True


async def test_disconnect_mid_stream_without_usage_is_estimated(
    gateway: Gateway, db: Db, fake_upstream: FakeUpstream
) -> None:
    await _leave_after_first_event(gateway, "fake-slow_no_usage_stream")
    await await_until(lambda: fake_upstream.state.cancelled.is_set(), message="upstream cancel")
    r = (await asyncio.to_thread(db.wait_records, 1))[0]
    assert r.outcome == "client_disconnected"
    assert r.usage_source == "estimated" and r.prompt_tokens == EST_PROMPT
    # Output: only what was relayed before the client left (well below the whole answer).
    assert 0 <= r.completion_tokens < 50
    assert r.amount == amount(EST_PROMPT, 0, r.completion_tokens) > D0
    assert r.needs_reconcile is True


def test_nonstream_disconnect_is_free_but_reconciled(
    gateway: Gateway, db: Db, fake_upstream: FakeUpstream
) -> None:
    fake_upstream.state.slow_seconds = 5.0
    with (
        gateway.client(timeout=httpx.Timeout(10, read=0.3)) as client,
        pytest.raises(httpx.ReadTimeout),
    ):
        client.post(
            URL,
            json=chat_body(model="fake-slow_response"),
            extensions={"trace": fake_upstream.wait_before_read},
        )
    assert fake_upstream.state.cancelled.wait(5)
    r = only_record(db)
    assert r.outcome == "client_disconnected" and r.amount == D0
    assert r.usage_source == "none" and r.needs_reconcile is True


async def test_disconnect_while_queued_is_free(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=1)
    model = "fake-hold_stream"
    async with gateway.async_client() as client:
        holder = asyncio.create_task(_read_stream(client, model))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        queued = asyncio.create_task(client.post(URL, json=chat_body(model=model)))
        await await_until(lambda: gateway.gate_stats(model).waiting == 1, message="queued")
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        # Client cancellation can finish before the server observes the disconnect.
        # Keep the only slot occupied until the gateway has removed the waiter.
        try:
            await await_until(lambda: gateway.gate_stats(model).waiting == 0, message="queue empty")
        finally:
            fake_upstream.state.hold.release()
            await holder
    assert len(fake_upstream.state.requests) == 1
    records = await asyncio.to_thread(db.wait_records, 2)
    left = [r for r in records if r.outcome == "client_disconnected"]
    assert len(records) == 2 and len(left) == 1
    assert left[0].amount == D0 and left[0].usage_source == "none"
    assert left[0].needs_reconcile is False and left[0].upstream_request_id is None


# --- upstream problems -------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
def test_upstream_error_status_is_free(stream: bool, gateway: Gateway, db: Db) -> None:
    with gateway.client() as client:
        response = client.post(URL, json=chat_body(model="fake-err_403_openai", stream=stream))
    assert response.status_code == 503
    r = only_record(db)
    assert r.outcome == "upstream_error" and r.amount == r.cost_amount == D0
    assert r.usage_source == "none" and r.needs_reconcile is False
    assert r.upstream_request_id == fx.UPSTREAM_X_REQUEST_ID


@pytest.mark.parametrize(
    ("model", "outcome", "overrides"),
    [
        ("fake-abort_stream", "upstream_stream_error", {}),
        ("fake-idle_stream", "upstream_idle_timeout", {"stream_idle_timeout": 0.2}),
    ],
)
def test_stream_broken_by_upstream_is_free_but_reconciled(
    model: str, outcome: str, overrides: dict, gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(**overrides)
    fake_upstream.state.slow_seconds = 2.0
    with (
        gateway.client() as client,
        client.stream("POST", URL, json=chat_body(model=model, stream=True)) as response,
    ):
        response.read()
    r = only_record(db)
    assert r.outcome == outcome and r.amount == D0 and r.needs_reconcile is True
    # The last usage seen is kept for reconciliation; cost reflects what upstream may bill.
    assert r.usage_source == "upstream" and r.completion_tokens > 0
    assert r.cost_amount == amount(r.prompt_tokens, r.cached_tokens, r.completion_tokens)


def test_unparsable_chunk_is_free_but_reconciled(gateway: Gateway, db: Db) -> None:
    with (
        gateway.client() as client,
        client.stream("POST", URL, json=chat_body(model="fake-bad_usage_stream", stream=True)) as r,
    ):
        r.read()
    record = only_record(db)
    assert record.outcome == "upstream_bad_chunk" and record.amount == D0
    assert record.needs_reconcile is True


def test_invalid_nonstream_body_is_502_free_reconciled(gateway: Gateway, db: Db) -> None:
    with gateway.client() as client:
        response = client.post(URL, json=chat_body(model="fake-bad_json_nonstream"))
    error = assert_openai_error(response, 502)
    assert error["code"] == "upstream_bad_response"
    assert "maintenance" not in response.text
    r = only_record(db)
    assert r.outcome == "upstream_bad_response" and r.amount == D0 and r.needs_reconcile


def test_unreachable_is_free_not_reconciled(gateway: Gateway, db: Db) -> None:
    with gateway.client() as client:
        assert client.post(URL, json=chat_body(model="fake-unreachable")).status_code == 502
    r = only_record(db)
    assert r.outcome == "upstream_unreachable" and r.amount == D0
    assert r.needs_reconcile is False and r.upstream_request_id is None


def test_nonstream_timeout_is_free_but_reconciled(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(non_stream_timeout=0.3)
    fake_upstream.state.slow_seconds = 3.0
    with gateway.client() as client:
        assert client.post(URL, json=chat_body(model="fake-slow_response")).status_code == 504
    r = only_record(db)
    assert r.outcome == "upstream_timeout" and r.amount == D0 and r.needs_reconcile is True


# --- gateway-side outcomes ---------------------------------------------------------------------


async def test_queue_timeout_and_revoked_while_queued_are_free(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=1, queue_timeout_seconds=0.3)
    model = "fake-hold_stream"
    victim = db.issue_key()
    async with gateway.async_client() as client, gateway.async_client(victim.plaintext) as vc:
        holder = asyncio.create_task(_read_stream(client, model))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        busy = await client.post(URL, json=chat_body(model=model))
        assert busy.status_code == 429
        gateway.proxy.settings.queue_timeout_seconds = 10
        queued = asyncio.create_task(vc.post(URL, json=chat_body(model=model)))
        await await_until(lambda: gateway.gate_stats(model).waiting == 1, message="queued")
        await asyncio.to_thread(db.revoke, victim.key_id)
        fake_upstream.state.hold.release()
        assert (await queued).status_code == 401
        await holder
    records = {r.outcome: r for r in await asyncio.to_thread(db.wait_records, 3)}
    assert set(records) == {"completed", "queue_timeout", "key_revoked"}
    for outcome in ("queue_timeout", "key_revoked"):
        r = records[outcome]
        assert r.amount == D0 and r.usage_source == "none" and r.needs_reconcile is False


def test_rejected_before_the_gate_leave_no_record(gateway: Gateway, db: Db) -> None:
    key = db.issue_key(models=["deepseek-v4.1-flash"], rpm=1)
    with gateway.client(key.plaintext) as client:
        assert client.post(URL, json=chat_body()).status_code == 200
        assert client.post(URL, json=chat_body()).status_code == 429  # RPM
        assert client.post(URL, json=chat_body(model="fake-ok")).status_code == 403
        assert client.post(URL, json=chat_body(model="nope")).status_code == 404
    with gateway.client("gw-invalid") as client:
        assert client.post(URL, json=chat_body()).status_code == 401
    assert len(db.wait_records(1)) == 1


def test_gateway_exception_still_records(
    gateway: Gateway, db: Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> bytes:
        raise RuntimeError("bug")

    monkeypatch.setattr(proxy, "rewrite_body", boom)
    with gateway.client() as client:
        response = client.post(URL, json=chat_body())
    assert assert_openai_error(response, 500)["code"] == "internal_error"
    r = only_record(db)
    assert r.outcome == "gateway_error" and r.amount == D0 and r.needs_reconcile is True
    gateway.wait_idle("deepseek-v4.1-flash")


# --- volume, failures, secrecy -----------------------------------------------------------------


async def test_100_disconnects_100_records_no_leak(
    gateway_factory, db: Db, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=4)
    for _ in range(10):
        await asyncio.gather(
            *(_leave_after_first_event(gateway, "fake-slow_stream") for _ in range(10))
        )
    records = await asyncio.to_thread(db.wait_records, 100, 15)
    assert len(records) == 100
    assert len({r.request_id for r in records}) == 100
    assert {r.outcome for r in records} == {"client_disconnected"}
    await asyncio.to_thread(gateway.wait_idle, "fake-slow_stream")


@pytest.mark.parametrize("stream", [False, True])
def test_write_failure_keeps_response_and_logs_everything(
    stream: bool,
    gateway: Gateway,
    db: Db,
    access_logs: AccessLogs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(self: BalanceRepository, *args: object) -> None:
        raise ConnectionError("database down")

    # Stage 4: record + charge are written by one settlement transaction.
    monkeypatch.setattr(BalanceRepository, "settle", fail)
    with gateway.client() as client:
        response = client.post(URL, json=chat_body(stream=stream))
        body = response.read()
    assert response.status_code == 200 and body
    rid = response.headers["x-request-id"]

    def failures() -> list[logging.LogRecord]:
        return [
            rec
            for rec in access_logs._caplog.records
            if rec.name == "gateway.billing" and rec.getMessage() == "settlement_failed"
        ]

    wait_until(lambda: bool(failures()), message="write failure log")
    [record] = failures()
    assert record.levelname == "ERROR"
    fields = record.fields  # type: ignore[attr-defined]
    assert fields["request_id"] == rid and fields["exc_type"] == "ConnectionError"
    for name in ("amount", "cost_amount", "prompt_tokens", "completion_tokens", "usage_source"):
        assert name in fields
    usage = fx.stream_chunks()[-1]["usage"] if stream else fx.nonstream_body()["usage"]
    expected = amount(usage["prompt_tokens"], 0, usage["completion_tokens"])
    assert fields["amount"] == str(expected)
    assert fields["charge_micro"] == round(expected * 1_000_000)

    # The alert is logged right after the failure line, from the gateway thread: wait for it.
    def write_failed_alerts() -> list[logging.LogRecord]:
        return [
            r
            for r in access_logs._caplog.records
            if r.name == "gateway.alert" and r.fields.get("tag") == "settlement_failed"  # type: ignore[attr-defined]
        ]

    wait_until(lambda: bool(write_failed_alerts()), message="write failure alert")
    assert any(
        a.fields["tag"] == "settlement_failed"  # type: ignore[attr-defined]
        for a in write_failed_alerts()
    )
    assert db.records() == []
    # Nothing was charged and the hold stays frozen (retries / the sweeper take over).
    balance = db.balance(gateway.key.customer_id)
    assert balance.balance_micro == DEFAULT_TEST_BALANCE_MICRO and balance.reserved_micro > 0


def test_no_prompt_output_or_key_in_records(gateway: Gateway, db: Db) -> None:
    with gateway.client() as client:
        client.post(URL, json=chat_body())
        client.post(URL, json=chat_body(stream=True)).read()
    db.wait_records(2)
    dump = db.dump_text()
    for text in [PROMPT_TEXT, gateway.gateway_key, gateway.upstream_key]:
        assert text not in dump
    for piece in fx.CONTENT_PIECES + fx.REASONING_PIECES:
        assert piece not in dump
