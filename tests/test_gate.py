"""Concurrency gate, per-key limiter and rate limiter (unit level, no network)."""

import asyncio
import random

import pytest

from app.core.gate import (
    Admission,
    GateTimeout,
    InMemoryConcurrencyGate,
    KeyConcurrencyLimiter,
)
from app.core.ratelimit import SlidingWindowRateLimiter

G = "default:model"


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_capacity_then_queue_then_handoff() -> None:
    gate = InMemoryConcurrencyGate()
    a = await gate.acquire(G, 2, "A", 1)
    b = await gate.acquire(G, 2, "A", 1)
    assert not a.waited and gate.stats(G).in_use == 2

    waiter = asyncio.create_task(gate.acquire(G, 2, "B", 5))
    await _settle()
    assert gate.stats(G).waiting == 1

    a.release()
    c = await waiter
    assert c.waited
    assert gate.stats(G).in_use == 2  # handed over, not freed
    a.release()  # idempotent
    assert gate.stats(G).in_use == 2
    b.release()
    c.release()
    assert gate.stats(G) == gate.stats(G).__class__(2, 0, 0)


async def test_no_barging_while_someone_waits() -> None:
    gate = InMemoryConcurrencyGate()
    held = await gate.acquire(G, 1, "A", 1)
    first = asyncio.create_task(gate.acquire(G, 1, "B", 5))
    await _settle()
    held.release()  # the slot goes to B's waiter...
    late = asyncio.create_task(gate.acquire(G, 1, "C", 0.2))  # ...not to a newcomer
    slot = await first
    with pytest.raises(GateTimeout):
        await late
    slot.release()
    assert gate.stats(G).in_use == 0


async def test_round_robin_between_customers_fifo_within() -> None:
    gate = InMemoryConcurrencyGate()
    held = await gate.acquire(G, 1, "A", 1)
    order: list[str] = []

    async def wait(customer: str, tag: str) -> None:
        slot = await gate.acquire(G, 1, customer, 5)
        order.append(tag)
        slot.release()

    tasks = []
    # A floods first, then B and C arrive.
    for tag in ("a1", "a2", "a3", "a4"):
        tasks.append(asyncio.create_task(wait("A", tag)))
        await _settle()
    for customer, tag in (("B", "b1"), ("C", "c1"), ("B", "b2")):
        tasks.append(asyncio.create_task(wait(customer, tag)))
        await _settle()
    held.release()
    await asyncio.gather(*tasks)
    assert order == ["a1", "b1", "c1", "a2", "b2", "a3", "a4"]
    assert gate.stats(G).in_use == 0


async def test_timeout_leaves_queue() -> None:
    gate = InMemoryConcurrencyGate()
    held = await gate.acquire(G, 1, "A", 1)
    with pytest.raises(GateTimeout):
        await gate.acquire(G, 1, "B", 0.05)
    assert gate.stats(G).waiting == 0
    held.release()
    assert gate.stats(G).in_use == 0  # nobody to hand to


async def test_cancelled_waiter_leaves_queue() -> None:
    gate = InMemoryConcurrencyGate()
    held = await gate.acquire(G, 1, "A", 1)
    task = asyncio.create_task(gate.acquire(G, 1, "B", 5))
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.stats(G).waiting == 0
    held.release()
    assert gate.stats(G).in_use == 0


async def test_slot_handed_over_at_the_moment_of_cancel_is_not_leaked() -> None:
    gate = InMemoryConcurrencyGate()
    held = await gate.acquire(G, 1, "A", 1)
    task = asyncio.create_task(gate.acquire(G, 1, "B", 5))
    other = asyncio.create_task(gate.acquire(G, 1, "C", 5))
    await _settle()
    held.release()  # B's future now holds the slot...
    task.cancel()  # ...but B is cancelled before it resumes
    with pytest.raises(asyncio.CancelledError):
        await task
    slot = await other  # the slot was passed on to C
    assert gate.stats(G).in_use == 1
    slot.release()
    assert gate.stats(G).in_use == 0


async def test_lowered_capacity_shrinks_before_serving() -> None:
    gate = InMemoryConcurrencyGate()
    slots = [await gate.acquire(G, 3, "A", 1) for _ in range(3)]
    waiter = asyncio.create_task(gate.acquire(G, 1, "B", 5))  # capacity now 1
    await _settle()
    slots[0].release()
    slots[1].release()
    await _settle()
    assert not waiter.done() and gate.stats(G).in_use == 1
    slots[2].release()
    (await waiter).release()
    assert gate.stats(G).in_use == 0


async def test_random_stress_never_exceeds_capacity_and_never_leaks() -> None:
    gate = InMemoryConcurrencyGate()
    rng = random.Random(1234)
    capacity = 4
    peak = 0

    async def worker(i: int) -> None:
        nonlocal peak
        try:
            slot = await gate.acquire(G, capacity, f"c{i % 7}", rng.choice([0.001, 0.01, 1]))
        except GateTimeout:
            return
        try:
            peak = max(peak, gate.stats(G).in_use)
            assert gate.stats(G).in_use <= capacity
            await asyncio.sleep(rng.random() / 200)
            if rng.random() < 0.1:
                raise RuntimeError("request failed")
        finally:
            slot.release()

    tasks = [asyncio.create_task(worker(i)) for i in range(1000)]
    await asyncio.sleep(0.01)
    for task in rng.sample(tasks, 150):
        task.cancel()  # clients going away at random points
    await asyncio.gather(*tasks, return_exceptions=True)
    assert peak == capacity
    stats = gate.stats(G)
    assert (stats.in_use, stats.waiting) == (0, 0)


def test_key_limiter_and_admission_release_once() -> None:
    limiter = KeyConcurrencyLimiter()
    assert limiter.try_acquire("k", 2) and limiter.try_acquire("k", 2)
    assert not limiter.try_acquire("k", 2)
    admission = Admission(limiter, "k")
    admission.release()
    admission.release()
    assert limiter.in_flight("k") == 1
    limiter.release("k")
    assert limiter.in_flight("k") == 0 and limiter._counts == {}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_sliding_window_rate_limiter() -> None:
    clock = FakeClock()
    limiter = SlidingWindowRateLimiter(60, clock)
    assert all(limiter.hit("k", 3).allowed for _ in range(3))
    clock.now += 20
    denied = limiter.hit("k", 3)
    assert not denied.allowed and denied.retry_after_seconds == 40
    assert limiter.hit("other", 3).allowed  # per key
    clock.now += 40  # the first three fall out of the window
    assert limiter.hit("k", 3).allowed
    clock.now += 0.5
    assert limiter.hit("k", 3).allowed and limiter.hit("k", 3).allowed
    assert not limiter.hit("k", 3).allowed  # rejected hits are not counted
    clock.now += 59.6
    assert limiter.hit("k", 3).allowed
