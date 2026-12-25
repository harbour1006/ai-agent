"""Balance holds and settlement (STAGE-4-TASKS.md).

Money is integer micro-yuan here. Prices are yuan per million tokens, which is exactly
micro-yuan per token.

- Hold (before the upstream gate): the whole request body's character count is taken as an
  upper bound for input tokens (at the full input price), plus ``max_tokens`` at the output price
  (``max_tokens`` also bounds thinking, UPSTREAM_NOTES §2). Rounded up to whole micro-yuan.
- Settlement: the stage 3 amount (exact at 8 decimals) rounded half up to micro-yuan, once.
  Usage record, charge entry, balance and hold change in one transaction (BalanceRepository).
- A failed settlement is retried with backoff for ``settlement_retry_window_seconds``; it is
  idempotent (unique request_id), so a retry can never charge twice.
- Except for unresolved settlements, orphaned holds are released by the sweeper at startup
  (single instance, docs/DECISIONS.md D-041), then periodically those older than
  ``hold_stale_seconds``.
"""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any

from app.config import ModelConfig, Settings
from app.core.journal import Done, Pending, SettlementJournal, Usage
from app.db.repo import BalanceRepository, HoldResult, SettleResult

if TYPE_CHECKING:
    from app.core.alerts import Alerter

logger = logging.getLogger("gateway.billing")

TAG_SETTLEMENT_FAILED = "settlement_failed"
TAG_SETTLEMENT_ABANDONED = "settlement_abandoned"
TAG_STALE_HOLD_RELEASED = "stale_hold_released"

_MICRO = Decimal(1_000_000)


def to_micro(amount_yuan: Decimal) -> int:
    """Round once, half up, to whole micro-yuan (PRD §7.6)."""
    return int((amount_yuan * _MICRO).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


@dataclass(frozen=True)
class PreparedRequest:
    body: bytes  # what is sent upstream
    hold_tokens_out: int  # output tokens assumed by the hold
    injected_max_tokens: bool


def prepare_request(
    body: bytes, payload: dict[str, Any], route: ModelConfig, model_rewrite: str | None
) -> PreparedRequest:
    """Apply the model rewrite (if any) and the max_tokens policy (decision 3).

    - ``max_tokens`` absent: inserted right after the opening brace, so every other byte of the
      body is unchanged. ``null``: replaced (the body is re-serialised).
    - Any other value is left alone. A positive integer bounds the hold; otherwise (negative,
      text...) the upstream will reject the request and the hold uses the default.
    - ``max_completion_tokens`` (not documented upstream) is left alone; a positive integer
      raises the hold if it is larger.
    """
    default = route.default_max_tokens
    reserialize = model_rewrite is not None
    if model_rewrite is not None:
        payload["model"] = model_rewrite
    injected = False
    if "max_tokens" not in payload or payload["max_tokens"] is None:
        injected = True
        if "max_tokens" in payload:
            reserialize = True
        payload["max_tokens"] = default
        if not reserialize:
            start = len(body) - len(body.lstrip())
            if body[start : start + 1] != b"{":  # cannot happen: payload is a JSON object
                reserialize = True
            else:
                insert = b'"max_tokens":' + str(default).encode() + b","
                body = body[: start + 1] + insert + body[start + 1 :]
    hold_out = _positive_int(payload.get("max_tokens")) or default
    extra = _positive_int(payload.get("max_completion_tokens"))
    if extra is not None:
        hold_out = max(hold_out, extra)
    if reserialize:
        body = json.dumps(payload, ensure_ascii=False).encode()
    return PreparedRequest(body, hold_out, injected)


def hold_amount_micro(body: bytes, output_tokens: int, route: ModelConfig) -> int:
    input_tokens = len(body.decode("utf-8", errors="replace"))
    micro = input_tokens * route.price_input + output_tokens * route.price_output
    return int(micro.to_integral_value(rounding=ROUND_CEILING))


class Settler:
    def __init__(self, repo: BalanceRepository, alerter: "Alerter", settings: Settings) -> None:
        self._repo = repo
        self._alerter = alerter
        self._settings = settings
        # Requests holding money in this process (from the hold until settled / abandoned).
        self._in_flight: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._journal = SettlementJournal(settings.settlement_journal_path)
        self._pending: set[str] = set()  # protected even after the retry window expires
        self._sweep_safe = False  # recover must finish reading before any orphan release

    def _journal_alert(self, operation: str, **details: object) -> None:
        tag = "settlement_journal_failed"
        fields = {"operation": operation, **details}
        logger.error(tag, extra={"fields": fields})
        self._alerter.notify(tag, fields)

    async def recover(self) -> None:
        """Replay before startup sweep. Unknown request IDs require manual review."""
        self._sweep_safe = False
        try:
            pending, damaged = await asyncio.to_thread(self._journal.load)
        except OSError as exc:
            self._journal_alert("read", exc_type=type(exc).__name__)
            return
        if damaged:
            self._journal_alert("corrupt", first_line=damaged[0], count=len(damaged))
        self._pending.update(pending)
        self._sweep_safe = not damaged
        for request_id, record in pending.items():
            if request_id in self._in_flight:
                continue
            if not await self._repo.recovery_owner(
                request_id, record.usage.customer_id, record.usage.key_id
            ):
                self._sweep_safe = False
                self._journal_alert("owner_mismatch")
                continue
            await self.settle(
                request_id, record.usage.customer_id, record.charge_micro, record.usage.model_dump()
            )

    def pending_recovery(self, request_id: str) -> bool:
        return request_id in self._pending

    async def _completed(self, request_id: str) -> None:
        if request_id in self._pending:
            self._pending.remove(request_id)
            try:
                await asyncio.to_thread(self._journal.append, Done(done=request_id))
            except OSError as exc:
                # Already committed. A future replay hits the DB's idempotency check.
                self._journal_alert("done", request_id=request_id, exc_type=type(exc).__name__)
        self._in_flight.discard(request_id)

    @property
    def in_flight(self) -> frozenset[str]:
        return frozenset(self._in_flight)

    async def hold(
        self, request_id: str, customer_id: uuid.UUID, amount_micro: int, **scope
    ) -> HoldResult:
        self._in_flight.add(request_id)  # before the DB call: the sweeper must not race us
        try:
            result = await self._repo.hold(request_id, customer_id, amount_micro, **scope)
        except BaseException:
            self._in_flight.discard(request_id)
            raise
        if not result.ok:
            self._in_flight.discard(request_id)
        return result

    async def settle(
        self, request_id: str, customer_id: uuid.UUID, charge_micro: int, values: dict
    ) -> SettleResult | None:
        """Settle now; on failure log, alert and retry in the background. Never raises."""
        self._in_flight.add(request_id)
        try:
            result = await self._repo.settle(request_id, customer_id, charge_micro, values)
        except Exception as exc:
            self._report_failure(TAG_SETTLEMENT_FAILED, values, charge_micro, exc)
            if request_id not in self._pending:
                self._pending.add(request_id)
                try:
                    usage = Usage.model_validate(values)
                    if usage.request_id != request_id or usage.customer_id != customer_id:
                        raise ValueError("inconsistent settlement identity")
                    record = Pending(charge_micro=charge_micro, usage=usage)
                    await asyncio.to_thread(self._journal.append, record)
                except (OSError, ValueError) as error:
                    self._journal_alert(
                        "pending", request_id=request_id, exc_type=type(error).__name__
                    )
            self._spawn(self._retry(request_id, customer_id, charge_micro, values))
            return None
        await self._completed(request_id)
        return result

    def forget(self, request_id: str) -> None:
        """Stop tracking a request that will never be settled; its hold goes to the sweeper."""
        self._in_flight.discard(request_id)

    async def _retry(
        self, request_id: str, customer_id: uuid.UUID, charge_micro: int, values: dict
    ) -> None:
        settings = self._settings
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.settlement_retry_window_seconds
        delay = settings.settlement_retry_initial_delay_seconds
        last: Exception | None = None
        try:
            while loop.time() + delay <= deadline:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
                try:
                    await self._repo.settle(request_id, customer_id, charge_micro, values)
                except Exception as exc:
                    last = exc
                    continue
                await self._completed(request_id)
                logger.warning(
                    "settlement_retry_succeeded", extra={"fields": {"request_id": request_id}}
                )
                return
            self._report_failure(
                TAG_SETTLEMENT_ABANDONED, values, charge_micro, last or TimeoutError()
            )
        finally:
            # Abandoned requests remain protected in _pending for replay / manual review.
            self._in_flight.discard(request_id)

    def _report_failure(
        self, tag: str, values: dict, charge_micro: int, exc: BaseException
    ) -> None:
        fields = {k: _loggable(v) for k, v in values.items()}
        logger.error(
            tag,
            extra={
                "fields": {**fields, "charge_micro": charge_micro, "exc_type": type(exc).__name__}
            },
        )
        self._alerter.notify(
            tag, {"request_id": values.get("request_id"), "exc_type": type(exc).__name__}
        )

    async def sweep(self, older_than_seconds: float | None = None) -> int:
        """Release holds not in flight here. ``None``: the configured stale age."""
        if not self._sweep_safe:
            return 0
        age = (
            self._settings.hold_stale_seconds
            if older_than_seconds is None
            else (older_than_seconds)
        )
        cutoff = datetime.now(UTC) - timedelta(seconds=age)
        released = 0
        for hold in await self._repo.held_holds(created_before=cutoff):
            if hold.request_id in self._in_flight or hold.request_id in self._pending:
                continue
            amount = await self._repo.release_hold(hold.request_id)
            if amount or hold.amount_micro == 0:
                released += 1
                logger.error(
                    TAG_STALE_HOLD_RELEASED,
                    extra={
                        "fields": {
                            "request_id": hold.request_id,
                            "customer_id": str(hold.customer_id),
                            "hold_micro": hold.amount_micro,
                        }
                    },
                )
        return released

    def start_sweeper(self) -> None:
        async def loop() -> None:
            while True:
                await asyncio.sleep(self._settings.hold_sweep_interval_seconds)
                try:
                    await self.sweep()
                except Exception as exc:
                    logger.error(
                        "hold_sweep_failed", extra={"fields": {"exc_type": type(exc).__name__}}
                    )

        self._spawn(loop())

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


def _loggable(value: object) -> object:
    if isinstance(value, Decimal | uuid.UUID | datetime):
        return str(value)
    return value
