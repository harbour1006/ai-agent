"""One usage record per request that entered forwarding (STAGE-3-TASKS.md T3.3).

A ``Meter`` is created when the request starts queuing for the upstream gate and collects
what happens; ``record()`` settles the billing and writes exactly one row. It is called from
the same places that release the gate slot (``finally`` / the stream's shielded finalizer),
so every path is covered: normal end, stream end, client disconnect, upstream error, timeouts,
any exception.

Billing rules (STAGE-3-TASKS.md, docs/DECISIONS.md D-032):

| outcome                                   | tokens                     | customer amount |
|-------------------------------------------|----------------------------|-----------------|
| completed, usage present                  | upstream usage             | charged         |
| completed, no usage                       | estimate (ERROR log)       | charged         |
| client left mid-stream (output relaying)  | last usage seen, else est. | charged         |
| client left before any output / non-stream| last usage seen, else none | 0, reconcile    |
| upstream error status, unreachable        | none                       | 0               |
| upstream timeout / stream broken / invalid| last usage seen, else none | 0, reconcile    |
| queue timeout, key revoked, left in queue | none                       | 0               |
| gateway exception                         | last usage seen, else none | 0, reconcile    |

``cost_amount`` (what the upstream likely charges us) is computed from whatever tokens are
recorded, whether or not the customer is charged.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from app.config import ModelConfig, Settings
from app.core.billing import to_micro
from app.core.estimate import CharCounts
from app.core.pricing import Prices, compute_amount
from app.core.usage import CompletionInfo
from app.db.models import USAGE_ESTIMATED, USAGE_NONE, USAGE_UPSTREAM

if TYPE_CHECKING:
    from app.core.alerts import Alerter
    from app.core.billing import Settler
    from app.core.logging import AccessLog

logger = logging.getLogger("gateway.metering")

TAG_USAGE_RECORD_WRITE_FAILED = "usage_record_write_failed"

# Outcomes (usage_records.outcome).
COMPLETED = "completed"
CLIENT_DISCONNECTED = "client_disconnected"
UPSTREAM_ERROR = "upstream_error"  # upstream answered with an error status
UPSTREAM_UNREACHABLE = "upstream_unreachable"  # connection never established
UPSTREAM_TIMEOUT = "upstream_timeout"
UPSTREAM_FAILED = "upstream_failed"  # connection lost after the request was sent
UPSTREAM_BAD_RESPONSE = "upstream_bad_response"  # 2xx body that cannot be parsed / rewritten
QUEUE_TIMEOUT = "queue_timeout"
ROUTE_CHANGED = "route_changed"
KEY_REVOKED = "key_revoked"
GATEWAY_ERROR = "gateway_error"
# Stream outcomes after output started are named as in the access log:
# upstream_stream_error, upstream_idle_timeout, upstream_stream_incomplete, upstream_bad_chunk.

_NOT_SENT = frozenset({QUEUE_TIMEOUT, KEY_REVOKED, ROUTE_CHANGED})
_NO_TOKENS = frozenset({UPSTREAM_ERROR, UPSTREAM_UNREACHABLE})


@dataclass
class Settlement:
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    reasoning_tokens: int | None
    usage_source: str
    charged: bool
    needs_reconcile: bool


@dataclass
class Meter:
    request_id: str
    customer_id: uuid.UUID
    key_id: uuid.UUID
    model: str  # as requested by the client
    stream: bool
    route: ModelConfig
    input_chars: CharCounts
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    outcome: str = GATEWAY_ERROR  # overwritten on every handled path
    forwarded: bool = False  # the request was sent upstream
    relaying: bool = False  # a 2xx stream reached the client (output may have started)
    info: CompletionInfo = field(default_factory=CompletionInfo)
    output_chars: CharCounts = field(default_factory=CharCounts)
    _recorded: bool = False

    # --- settlement -----------------------------------------------------------------------

    def _upstream_usage(self) -> tuple[int, int, int, int | None] | None:
        usage = self.info.normalized_usage
        if usage is None or usage["prompt_tokens"] is None or usage["completion_tokens"] is None:
            return None
        return (
            usage["prompt_tokens"],
            usage["cached_tokens"] or 0,
            usage["completion_tokens"],
            usage["reasoning_tokens"],
        )

    def settle(self, settings: Settings) -> Settlement:
        upstream = self._upstream_usage()

        def from_upstream(charged: bool, reconcile: bool) -> Settlement:
            assert upstream is not None
            return Settlement(*upstream, USAGE_UPSTREAM, charged, reconcile)

        def estimated(charged: bool, reconcile: bool) -> Settlement:
            prompt = self.input_chars.tokens(
                settings.estimate_cjk_tokens_per_char, settings.estimate_other_tokens_per_char
            )
            completion = self.output_chars.tokens(
                settings.estimate_cjk_tokens_per_char, settings.estimate_other_tokens_per_char
            )
            return Settlement(prompt, 0, completion, None, USAGE_ESTIMATED, charged, reconcile)

        def nothing(reconcile: bool) -> Settlement:
            return Settlement(0, 0, 0, None, USAGE_NONE, False, reconcile)

        def seen_or_nothing(reconcile: bool) -> Settlement:
            return from_upstream(False, reconcile) if upstream else nothing(reconcile)

        outcome = self.outcome
        if outcome == COMPLETED:
            if upstream:
                return from_upstream(True, False)
            logger.error(
                "usage_missing_estimated",
                extra={"fields": {"request_id": self.request_id, "stream": self.stream}},
            )
            return estimated(True, True)
        if outcome == CLIENT_DISCONNECTED:
            if not self.forwarded:
                return nothing(False)  # left while queued
            if self.stream and self.relaying:
                return from_upstream(True, True) if upstream else estimated(True, True)
            return seen_or_nothing(True)  # nothing delivered: not charged, check upstream bill
        if outcome in _NOT_SENT or (outcome in _NO_TOKENS):
            return nothing(False)
        # Upstream timeout, broken stream, invalid response, gateway exception.
        return seen_or_nothing(self.forwarded)

    # --- writing --------------------------------------------------------------------------

    def values(self, settings: Settings, log: "AccessLog") -> dict:
        s = self.settle(settings)
        route = self.route
        price = Prices(route.price_input, route.price_cached, route.price_output)
        cost = Prices(route.cost_input, route.cost_cached, route.cost_output)
        has_tokens = s.usage_source != USAGE_NONE
        args = (s.prompt_tokens, s.cached_tokens, s.completion_tokens)
        return {
            "request_id": self.request_id,
            "upstream_request_id": log.upstream_header_request_id,
            "customer_id": self.customer_id,
            "key_id": self.key_id,
            "model": self.model,
            **getattr(route, "billing_metadata", {}),
            "sent_model": log.upstream_model if self.forwarded else None,
            "upstream_model_reported": self.info.response_model,
            "stream": self.stream,
            "started_at": self.started_at,
            "finished_at": datetime.now(UTC),
            "outcome": self.outcome,
            "prompt_tokens": s.prompt_tokens,
            "cached_tokens": min(s.cached_tokens, s.prompt_tokens),
            "completion_tokens": s.completion_tokens,
            "reasoning_tokens": s.reasoning_tokens,
            "usage_source": s.usage_source,
            "price_input": price.input,
            "price_cached": price.cached,
            "price_output": price.output,
            "amount": compute_amount(*args, price, self.request_id) if s.charged else Decimal("0"),
            "cost_input": cost.input,
            "cost_cached": cost.cached,
            "cost_output": cost.output,
            "cost_amount": compute_amount(*args, cost, self.request_id)
            if has_tokens
            else Decimal("0"),
            "needs_reconcile": s.needs_reconcile,
        }

    async def record(
        self, settings: Settings, settler: "Settler", alerter: "Alerter", log: "AccessLog"
    ) -> None:
        """Write the record and settle the hold, once (STAGE-4: one transaction).

        Never raises: a failure is logged in full, alerted and retried by the settler.
        """
        if self._recorded:
            return
        self._recorded = True
        values: dict = {"request_id": self.request_id}
        try:
            values = self.values(settings, log)
            charge = to_micro(values["amount"])
        except Exception as exc:  # a bug: nothing to settle with, the hold goes to the sweeper
            fields = {k: _loggable(v) for k, v in values.items()}
            logger.error(
                TAG_USAGE_RECORD_WRITE_FAILED,
                extra={"fields": {**fields, "exc_type": type(exc).__name__}},
            )
            alerter.notify(
                TAG_USAGE_RECORD_WRITE_FAILED,
                {"request_id": self.request_id, "exc_type": type(exc).__name__},
            )
            settler.forget(self.request_id)
            return
        log.charged_micro = charge
        result = await settler.settle(self.request_id, self.customer_id, charge, values)
        if result is not None:
            log.balance_after_micro = result.balance_after_micro


def _loggable(value: object) -> object:
    if isinstance(value, Decimal | uuid.UUID | datetime):
        return str(value)
    return value
