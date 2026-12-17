"""End-to-end admission: whitelist, /v1/models, RPM, key concurrency, gate, queue, fairness,
revocation while queued and slot leak checks (STAGE-2-TASKS.md "必须有的测试")."""

import asyncio
import time

import httpx
import pytest

from app.core.ratelimit import SlidingWindowRateLimiter
from tests.conftest import AccessLogs, Db, FakeUpstream, Gateway, chat_body
from tests.test_gate import FakeClock
from tests.test_proxy import assert_openai_error

URL = "/v1/chat/completions"


def wait_until(predicate, timeout: float = 5.0, message: str = "condition") -> None:  # noqa: ANN001
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message}")


async def await_until(predicate, within: float = 5.0, message: str = "condition") -> None:  # noqa: ANN001
    # Polls state owned by the gateway / fake upstream threads, so no asyncio.Event is possible.
    try:
        async with asyncio.timeout(within):
            while not predicate():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
    except TimeoutError:
        raise AssertionError(f"timed out waiting for {message}") from None


async def _read_stream(client: httpx.AsyncClient, model: str, content: str = "hi") -> bytes:
    body = chat_body(model=model, stream=True)
    body["messages"] = [{"role": "user", "content": content}]
    async with client.stream("POST", URL, json=body) as response:
        assert response.status_code == 200, await response.aread()
        return await response.aread()


# --- whitelist and /v1/models ----------------------------------------------------------------


def test_model_whitelist_and_models_endpoint(
    gateway: Gateway, fake_upstream: FakeUpstream, db: Db
) -> None:
    key = db.issue_key(models=["deepseek-v4.1-flash", "fake-ok"])
    with gateway.client(key.plaintext) as client:
        denied = client.post(URL, json=chat_body(model="fake-steady_stream"))
        allowed = client.post(URL, json=chat_body(model="DeepSeek-V4.1-Flash"))  # any case
        listed = client.get("/v1/models")
    assert assert_openai_error(denied, 403)["code"] == "model_not_allowed"
    assert allowed.status_code == 200
    assert len(fake_upstream.state.requests) == 1  # the denied one never reached upstream
    assert listed.status_code == 200
    assert listed.json()["object"] == "list"
    assert [m["id"] for m in listed.json()["data"]] == ["fake-ok", "deepseek-v4.1-flash"]
    assert all(m["object"] == "model" for m in listed.json()["data"])

    nothing = db.issue_key(models=[])
    with gateway.client(nothing.plaintext) as client:
        assert client.get("/v1/models").json()["data"] == []
        assert client.post(URL, json=chat_body()).status_code == 403

    everything = db.issue_key(models=["*"])
    with gateway.client(everything.plaintext) as client:
        ids = {m["id"] for m in client.get("/v1/models").json()["data"]}
    assert ids == {m.id for m in gateway.settings.models or []}

    assert_openai_error(httpx.get(f"{gateway.url}/v1/models"), 401)


# --- RPM -------------------------------------------------------------------------------------


def test_rpm_limit_and_recovery(
    gateway_factory, fake_upstream: FakeUpstream, db: Db, access_logs: AccessLogs
) -> None:
    clock = FakeClock()
    gateway = gateway_factory(rate_limiter=SlidingWindowRateLimiter(60, clock))
    key = db.issue_key(rpm=2)
    with gateway.client(key.plaintext) as client:
        assert client.post(URL, json=chat_body()).status_code == 200
        clock.now += 10
        assert client.post(URL, json=chat_body()).status_code == 200
        limited = client.post(URL, json=chat_body())
        error = assert_openai_error(limited, 429)
        assert error["code"] == "rate_limit_exceeded"
        assert error["type"] == "rate_limit_error"
        assert "requests-per-minute" in error["message"]
        assert limited.headers["retry-after"] == "50"
        assert len(fake_upstream.state.requests) == 2  # not forwarded

        clock.now += 50  # the first request leaves the window
        assert client.post(URL, json=chat_body()).status_code == 200
    _, log = access_logs.wait(limited.headers["x-request-id"])
    assert log["error"] == "rate_limit_exceeded" and log["gate_outcome"] is None


# --- per-key concurrency ---------------------------------------------------------------------


async def test_key_concurrency_limit(gateway: Gateway, fake_upstream: FakeUpstream, db: Db) -> None:
    key = db.issue_key(concurrency=1)
    async with gateway.async_client(key.plaintext) as client:
        holder = asyncio.create_task(_read_stream(client, "fake-hold_stream"))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        second = await client.post(URL, json=chat_body(model="fake-hold_stream"))
        assert assert_openai_error(second, 429)["code"] == "concurrency_limit_exceeded"
        fake_upstream.state.hold.release()
        await holder
    gateway.wait_idle("fake-hold_stream")


# --- gate ------------------------------------------------------------------------------------


async def test_50_streams_never_exceed_gate(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    gateway = gateway_factory(gate_default_concurrency=4)
    fake_upstream.state.chunk_delay = 0.02
    async with gateway.async_client() as client:
        bodies = await asyncio.gather(
            *(_read_stream(client, "fake-steady_stream") for _ in range(50))
        )
    assert all(b.endswith(b"data: [DONE]\n\n") for b in bodies)
    assert fake_upstream.state.max_in_flight == 4  # saturated, never above
    gateway.wait_idle("fake-steady_stream")
    stats = gateway.gate_stats("fake-steady_stream")
    assert (stats.capacity, stats.in_use, stats.waiting) == (4, 0, 0)
    outcomes = {r.fields["gate_outcome"] for r in access_logs.records()}  # type: ignore[attr-defined]
    assert outcomes == {"passed", "queued"}


async def test_queue_timeout_returns_429_and_is_not_forwarded(
    gateway_factory, fake_upstream: FakeUpstream, access_logs: AccessLogs
) -> None:
    gateway = gateway_factory(
        gate_default_concurrency=1, queue_timeout_seconds=0.3, server_busy_retry_after_seconds=7
    )
    async with gateway.async_client() as client:
        holder = asyncio.create_task(_read_stream(client, "fake-hold_stream"))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        busy = await client.post(URL, json=chat_body(model="fake-hold_stream"))
        assert len(fake_upstream.state.requests) == 1
        fake_upstream.state.hold.release()
        await holder
    error = assert_openai_error(busy, 429)
    assert error["code"] == "server_busy"
    assert busy.headers["retry-after"] == "7"
    _, log = access_logs.wait(busy.headers["x-request-id"])
    assert log["gate_outcome"] == "timeout"
    assert log["queue_wait_ms"] >= 300
    gateway.wait_idle("fake-hold_stream")


async def test_upstream_429_is_upstream_rate_limited(gateway: Gateway) -> None:
    async with gateway.async_client() as client:
        response = await client.post(URL, json=chat_body(model="fake-err_429_spring"))
    assert assert_openai_error(response, 429)["code"] == "upstream_rate_limited"
    gateway.wait_idle("fake-err_429_spring")


async def test_fairness_between_customers(
    gateway_factory, fake_upstream: FakeUpstream, db: Db
) -> None:
    gateway = gateway_factory(gate_default_concurrency=2)
    state = fake_upstream.state
    a = db.issue_key(concurrency=50)
    b = db.issue_key(concurrency=50)  # another customer
    model = "fake-hold_stream"
    async with gateway.async_client(a.plaintext) as ca, gateway.async_client(b.plaintext) as cb:
        tasks = [asyncio.create_task(_read_stream(ca, model, "A")) for _ in range(2)]
        await await_until(lambda: len(state.requests) == 2, message="A holds both slots")
        tasks += [asyncio.create_task(_read_stream(ca, model, "A")) for _ in range(6)]
        await await_until(lambda: gateway.gate_stats(model).waiting == 6, message="A queued")
        tasks.append(asyncio.create_task(_read_stream(cb, model, "B")))
        await await_until(lambda: gateway.gate_stats(model).waiting == 7, message="B queued")

        state.hold.release()
        state.hold.release()  # two slots free up
        await await_until(lambda: len(state.requests) == 4, message="next two served")
        senders = [body["messages"][0]["content"] for body in state.bodies()]
        # B is served within the first two freed slots, not after A's whole backlog.
        assert senders.count("B") == 1 and senders.count("A") == 3

        for _ in range(20):
            state.hold.release()
        await asyncio.gather(*tasks)
    gateway.wait_idle(model)


async def test_revocation_applies_to_queued_requests(
    gateway_factory, fake_upstream: FakeUpstream, db: Db, access_logs: AccessLogs
) -> None:
    gateway = gateway_factory(gate_default_concurrency=1)
    state = fake_upstream.state
    victim = db.issue_key()
    model = "fake-hold_stream"
    async with (
        gateway.async_client() as holder_client,
        gateway.async_client(victim.plaintext) as victim_client,
    ):
        holder = asyncio.create_task(_read_stream(holder_client, model, "holder"))
        await await_until(lambda: len(state.requests) == 1, message="holder")
        queued = asyncio.create_task(victim_client.post(URL, json=chat_body(model=model)))
        await await_until(lambda: gateway.gate_stats(model).waiting == 1, message="queued")

        db.revoke(victim.key_id)
        state.hold.release()  # the slot goes to the (now revoked) queued request
        response = await queued
        await holder

        assert assert_openai_error(response, 401)["code"] == "invalid_api_key"
        assert len(state.requests) == 1  # never forwarded
        again = await victim_client.post(URL, json=chat_body())
        assert assert_openai_error(again, 401)["code"] == "invalid_api_key"
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["gate_outcome"] == "queued" and log["status"] == 401
    gateway.wait_idle(model)


# --- slot leaks ------------------------------------------------------------------------------


async def _disconnect_mid_stream(client: httpx.AsyncClient) -> None:
    async with client.stream(
        "POST", URL, json=chat_body(model="fake-slow_stream", stream=True)
    ) as r:
        async for _ in r.aiter_raw():
            break  # leave after the first chunk


async def _upstream_aborts(client: httpx.AsyncClient) -> None:
    await _read_stream(client, "fake-abort_stream")


async def _upstream_idle_timeout(client: httpx.AsyncClient) -> None:
    await _read_stream(client, "fake-idle_stream")


@pytest.mark.parametrize(
    ("scenario", "model", "overrides"),
    [
        (_disconnect_mid_stream, "fake-slow_stream", {}),
        (_upstream_aborts, "fake-abort_stream", {}),
        # Only the timeout scenario gets a short idle timeout. httpx's read timeout also bounds
        # the wait for the response headers and the first chunk, so it must stay well above
        # header latency under load (0.05 s was not), yet below the fake upstream's 1 s silence
        # so that the timeout still happens between two chunks.
        (_upstream_idle_timeout, "fake-idle_stream", {"stream_idle_timeout": 0.3}),
    ],
    ids=["client_disconnect", "upstream_abort", "upstream_timeout"],
)
async def test_no_slot_leak_after_100_failures(
    gateway_factory, fake_upstream: FakeUpstream, scenario, model: str, overrides: dict
) -> None:
    gateway = gateway_factory(gate_default_concurrency=4, **overrides)
    fake_upstream.state.slow_seconds = 1.0
    async with gateway.async_client() as client:
        for _ in range(10):
            await asyncio.gather(*(scenario(client) for _ in range(10)))
    gateway.wait_idle(model)
    assert gateway.gate_stats(model).capacity == 4


async def test_no_leak_when_clients_leave_the_queue(
    gateway_factory, fake_upstream: FakeUpstream
) -> None:
    gateway = gateway_factory(gate_default_concurrency=1)
    model = "fake-hold_stream"
    async with gateway.async_client() as client:
        holder = asyncio.create_task(_read_stream(client, model))
        await await_until(lambda: len(fake_upstream.state.requests) == 1, message="holder")
        queued = [
            asyncio.create_task(client.post(URL, json=chat_body(model=model))) for _ in range(20)
        ]
        await await_until(lambda: gateway.gate_stats(model).waiting == 20, message="queued")
        for task in queued:
            task.cancel()  # the clients go away while waiting
        await asyncio.gather(*queued, return_exceptions=True)
        await await_until(lambda: gateway.gate_stats(model).waiting == 0, message="queue empty")
        fake_upstream.state.hold.release()
        await holder
    gateway.wait_idle(model)
    assert len(fake_upstream.state.requests) == 1


def test_log_fields_for_admitted_request(gateway: Gateway, access_logs: AccessLogs) -> None:
    with gateway.client() as client:
        response = client.post(URL, json=chat_body())
    _, log = access_logs.wait(response.headers["x-request-id"])
    assert log["customer_id"] == str(gateway.key.customer_id)
    assert log["key_id"] == str(gateway.key.key_id)
    assert log["gate_outcome"] == "passed"
    assert isinstance(log["queue_wait_ms"], int)
