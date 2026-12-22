"""Upstream concurrency gate with a fair queue, and per-key concurrency (STAGE-2-TASKS.md T2.6).

Interfaces + in-memory implementations (single instance, one event loop). Everything here runs
on the event loop thread; ``release`` is synchronous so it can be called from any ``finally``.

Gate rules:
- At most ``capacity`` slots per gate key ("upstream account : model").
- No barging: while anyone waits, a freed slot is handed directly to the next waiter.
- Waiters are grouped per customer; customers are served round-robin, FIFO within a customer.
- A waiter that times out or is cancelled leaves the queue. If a slot was handed to it at that
  very moment, the slot is passed on, so it can never leak.
"""

import asyncio
from collections import OrderedDict, deque
from collections.abc import Hashable
from dataclasses import dataclass, field
from typing import Protocol


class GateTimeout(Exception):
    """No slot became free within the queue timeout."""


@dataclass(frozen=True)
class GateStats:
    capacity: int
    in_use: int
    waiting: int


class GateSlot:
    """A held slot. ``release`` is idempotent."""

    def __init__(self, gate: "InMemoryConcurrencyGate", gate_key: str, waited: bool) -> None:
        self._gate = gate
        self.gate_key = gate_key
        self.waited = waited
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._gate._release(self.gate_key)


class ConcurrencyGate(Protocol):
    def configure(self, key: str, capacity: int, revision: int) -> None: ...

    async def acquire(
        self, gate_key: str, capacity: int, customer: Hashable, queue_timeout: float
    ) -> GateSlot: ...

    def stats(self, gate_key: str) -> GateStats: ...


@dataclass
class _GateState:
    capacity: int
    in_use: int = 0
    # customer -> FIFO of waiter futures; dict order is the round-robin order.
    queues: OrderedDict[Hashable, deque[asyncio.Future[None]]] = field(default_factory=OrderedDict)

    def waiting(self) -> int:
        return sum(1 for q in self.queues.values() for f in q if not f.done())

    def next_waiter(self) -> asyncio.Future[None] | None:
        """Pop the next live waiter, rotating customers."""
        while self.queues:
            customer, queue = self.queues.popitem(last=False)
            while queue:
                future = queue.popleft()
                if not future.done():
                    if queue:
                        self.queues[customer] = queue  # back of the rotation
                    return future
        return None


class InMemoryConcurrencyGate:
    def __init__(self) -> None:
        self._gates: dict[str, _GateState] = {}
        self._revisions: dict[str, int] = {}

    def configure(self, key: str, capacity: int, revision: int) -> None:
        if revision <= self._revisions.get(key, 0):
            return
        self._revisions[key] = revision
        state = self._gates.setdefault(key, _GateState(capacity))
        state.capacity = capacity
        while state.in_use < capacity:
            waiter = state.next_waiter()
            if waiter is None:
                break
            state.in_use += 1
            waiter.set_result(None)

    def _state(self, gate_key: str, capacity: int) -> _GateState:
        state = self._gates.get(gate_key)
        if state is None:
            state = self._gates[gate_key] = _GateState(capacity)
        if gate_key not in self._revisions:
            state.capacity = capacity
        return state

    async def acquire(
        self, gate_key: str, capacity: int, customer: Hashable, queue_timeout: float
    ) -> GateSlot:
        state = self._state(gate_key, capacity)
        if state.in_use < state.capacity and state.waiting() == 0:
            state.in_use += 1
            return GateSlot(self, gate_key, waited=False)

        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        state.queues.setdefault(customer, deque()).append(future)
        try:
            async with asyncio.timeout(queue_timeout):
                await asyncio.shield(future)
        except BaseException as exc:
            if future.done() and not future.cancelled():
                # A slot was handed over just as we gave up: pass it on, never leak it.
                self._release(gate_key)
            else:
                future.cancel()  # skipped (and dropped) by next_waiter
            if isinstance(exc, TimeoutError):
                raise GateTimeout() from None
            raise
        return GateSlot(self, gate_key, waited=True)

    def _release(self, gate_key: str) -> None:
        state = self._gates[gate_key]
        # If capacity was lowered below in_use, shrink first instead of serving a waiter.
        if state.in_use <= state.capacity:
            waiter = state.next_waiter()
            if waiter is not None:
                waiter.set_result(None)  # the slot moves to the waiter; in_use unchanged
                return
        state.in_use -= 1

    def stats(self, gate_key: str) -> GateStats:
        state = self._gates.get(gate_key)
        if state is None:
            return GateStats(0, 0, 0)
        return GateStats(state.capacity, state.in_use, state.waiting())


class KeyConcurrencyLimiter:
    """In-flight requests per API key (held slots and queued requests both count)."""

    def __init__(self) -> None:
        self._counts: dict[Hashable, int] = {}

    def try_acquire(self, key: Hashable, limit: int | None) -> bool:
        count = self._counts.get(key, 0)
        if limit is not None and count >= limit:
            return False
        self._counts[key] = count + 1
        return True

    def release(self, key: Hashable) -> None:
        count = self._counts.get(key, 0) - 1
        if count > 0:
            self._counts[key] = count
        else:
            self._counts.pop(key, None)

    def in_flight(self, key: Hashable) -> int:
        return self._counts.get(key, 0)


class Admission:
    """Everything one request holds: its key's in-flight count and, once granted, a gate slot.

    ``release`` is idempotent and must run on every path (normal end, stream end, client
    disconnect, upstream error, timeout, any exception).
    """

    def __init__(
        self, key_limiter: KeyConcurrencyLimiter, key: Hashable, shared: Hashable | None = None
    ) -> None:
        self._key_limiter = key_limiter
        self._key = key
        self._shared = shared
        self.slot: GateSlot | None = None
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self.slot is not None:
            self.slot.release()
        self._key_limiter.release(self._key)
        if self._shared is not None:
            self._key_limiter.release(self._shared)
