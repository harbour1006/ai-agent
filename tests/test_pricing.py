"""Pricing (STAGE-3-TASKS.md T3.2) and estimation (T3.4): pure functions."""

import logging
from decimal import Decimal

import pytest

from app.core.estimate import CharCounts, add_choice_chars, count_request_chars
from app.core.pricing import Prices, compute_amount

PRICES = Prices(Decimal("2"), Decimal("0.04"), Decimal("8"))


def test_measured_example() -> None:
    # UPSTREAM_NOTES E1/E2: prompt 1830 incl. 1792 cache hits, completion 30.
    amount = compute_amount(1830, 1792, 30, PRICES)
    assert amount == Decimal("0.00038768")
    assert isinstance(amount, Decimal)


def test_thinking_is_not_charged_twice() -> None:
    # completion_tokens already includes reasoning; nothing else is added for it.
    with_thinking = compute_amount(37, 0, 50, PRICES)  # 50 completion, of which 50 reasoning
    assert with_thinking == Decimal(37 * 2 + 50 * 8) / Decimal(1_000_000)
    assert with_thinking == compute_amount(37, 0, 50, PRICES)


@pytest.mark.parametrize(
    ("prompt", "cached", "completion", "expected"),
    [
        (0, 0, 0, Decimal("0")),
        (1, 0, 0, Decimal("0.000002")),
        (0, 0, 1, Decimal("0.000008")),
        (1, 1, 0, Decimal("0.00000004")),
        (10**12, 0, 10**12, Decimal("10000000.00000000")),
        (10**15, 10**15, 0, Decimal("40000000.00000000")),
    ],
)
def test_boundaries(prompt: int, cached: int, completion: int, expected: Decimal) -> None:
    assert compute_amount(prompt, cached, completion, PRICES) == expected


def test_cached_greater_than_prompt_is_capped_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="gateway.pricing")
    assert compute_amount(10, 15, 0, PRICES, "req_x") == compute_amount(10, 10, 0, PRICES)
    [record] = caplog.records
    assert record.levelname == "ERROR" and record.getMessage() == "cached_tokens_exceed_prompt"


def test_rounding_is_once_half_up_to_8_places() -> None:
    odd = Prices(Decimal("0.000003"), Decimal("0"), Decimal("0"))  # 3e-12 yuan per token
    assert compute_amount(5, 0, 0, odd) == Decimal("0")
    assert compute_amount(5_000, 0, 0, odd) == Decimal("0.00000002")  # 1.5e-8 -> 2e-8


def test_negative_rejected() -> None:
    with pytest.raises(ValueError):
        compute_amount(-1, 0, 0, PRICES)


# --- estimation ------------------------------------------------------------------------------


def test_char_counts_and_rates() -> None:
    counts = CharCounts()
    counts.add_text("你好，世界")  # 5 CJK (full-width comma included)
    counts.add_text("hello world")  # 11 other
    counts.add_text("こんにちは안녕")  # 7 CJK (kana + hangul)
    assert (counts.cjk, counts.other) == (12, 11)
    # 12 * 0.5 + 11 * 0.25 = 8.75 -> rounded down
    assert counts.tokens(Decimal("0.5"), Decimal("0.25")) == 8
    assert CharCounts().tokens(Decimal("0.5"), Decimal("0.25")) == 0


def test_request_text_counted() -> None:
    payload = {
        "messages": [
            {"role": "system", "content": "ab"},
            {"role": "user", "content": [{"type": "text", "text": "中文"}, {"type": "image_url"}]},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"function": {"name": "f", "arguments": '{"x":1}'}}],
            },
            "not a message",
        ],
        "tools": [{"function": {"description": "not counted"}}],
    }
    counts = count_request_chars(payload)
    assert (counts.cjk, counts.other) == (2, 2 + 7)
    assert count_request_chars({}) == CharCounts()


def test_output_text_counted() -> None:
    counts = CharCounts()
    chunk = {
        "choices": [
            {
                "delta": {
                    "content": "ab",
                    "reasoning_content": "思考",
                    "tool_calls": [{"function": {"arguments": "{}"}}],
                }
            }
        ]
    }
    add_choice_chars(counts, chunk, "delta")
    add_choice_chars(counts, {"choices": []}, "delta")
    add_choice_chars(counts, {"choices": [{"delta": None}]}, "delta")
    assert (counts.cjk, counts.other) == (2, 4)
