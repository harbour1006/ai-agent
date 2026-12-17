"""Pricing (STAGE-3-TASKS.md T3.2). Pure functions on Decimal, never float.

amount = ((prompt - cached) * input + cached * cached_price + completion * output) / 1,000,000

- Prices are yuan per million tokens; ``prompt_tokens`` already includes cache hits and
  ``completion_tokens`` already includes thinking (UPSTREAM_NOTES E1): thinking is never added.
- The result is rounded once, to 8 decimal places (half up), and stored as NUMERIC(20, 8).
  With prices of at most 2 decimals this is exact. Rounding to whole micro-yuan (PRD §7.6)
  happens at deduction time in stage 4 (docs/DECISIONS.md D-031).
"""

import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

logger = logging.getLogger("gateway.pricing")

AMOUNT_QUANTUM = Decimal("0.00000001")
_PER_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Prices:
    input: Decimal
    cached: Decimal
    output: Decimal


def compute_amount(
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
    prices: Prices,
    request_id: str | None = None,
) -> Decimal:
    if min(prompt_tokens, cached_tokens, completion_tokens) < 0:
        raise ValueError("token counts must not be negative")
    if cached_tokens > prompt_tokens:
        logger.error(
            "cached_tokens_exceed_prompt",
            extra={
                "fields": {
                    "request_id": request_id,
                    "prompt_tokens": prompt_tokens,
                    "cached_tokens": cached_tokens,
                }
            },
        )
        cached_tokens = prompt_tokens
    raw = (
        (prompt_tokens - cached_tokens) * prices.input
        + cached_tokens * prices.cached
        + completion_tokens * prices.output
    ) / _PER_MILLION
    return raw.quantize(AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)
