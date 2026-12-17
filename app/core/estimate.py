"""Token estimation when the upstream gives no usable usage (STAGE-3-TASKS.md T3.4).

Only character counts are kept, never the text: CJK characters x 0.5 token, others x 0.25
(configurable), rounded down, so estimates err on the low side.
- Input: text of the request's messages (string content, text parts, tool-call arguments).
- Output: content, reasoning_content and tool-call arguments actually relayed to the client.
"""

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from typing import Any

# Chinese / Japanese / Korean scripts plus CJK punctuation and full-width forms.
_CJK_RANGES = (
    (0x1100, 0x11FF),  # Hangul Jamo
    (0x2E80, 0x2FDF),  # CJK radicals, Kangxi radicals
    (0x3000, 0x303F),  # CJK symbols and punctuation
    (0x3040, 0x30FF),  # Hiragana, Katakana
    (0x3100, 0x31FF),  # Bopomofo, Hangul compatibility jamo, Kanbun, Katakana ext.
    (0x3200, 0x4DBF),  # enclosed CJK, compatibility, CJK ext. A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0xA960, 0xA97F),  # Hangul Jamo ext. A
    (0xAC00, 0xD7FF),  # Hangul syllables, Jamo ext. B
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0xFE30, 0xFE4F),  # CJK compatibility forms
    (0xFF00, 0xFFEF),  # half-width and full-width forms
    (0x20000, 0x3FFFF),  # CJK ext. B and later
)


def _is_cjk(code: int) -> bool:
    return any(lo <= code <= hi for lo, hi in _CJK_RANGES)


@dataclass
class CharCounts:
    cjk: int = 0
    other: int = 0

    def add_text(self, text: object) -> None:
        if not isinstance(text, str):
            return
        for char in text:
            if _is_cjk(ord(char)):
                self.cjk += 1
            else:
                self.other += 1

    def tokens(self, cjk_rate: Decimal, other_rate: Decimal) -> int:
        value = self.cjk * cjk_rate + self.other * other_rate
        return int(value.to_integral_value(rounding=ROUND_FLOOR))


def _add_tool_calls(counts: CharCounts, tool_calls: object) -> None:
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if isinstance(call, dict) and isinstance(call.get("function"), dict):
                counts.add_text(call["function"].get("arguments"))


def count_request_chars(payload: dict[str, Any]) -> CharCounts:
    counts = CharCounts()
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return counts
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            counts.add_text(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    counts.add_text(part.get("text"))
        _add_tool_calls(counts, message.get("tool_calls"))
    return counts


def add_output_chars(counts: CharCounts, message: object) -> None:
    """Count one ``choices[i].message`` (non-stream) or ``choices[i].delta`` (stream)."""
    if not isinstance(message, dict):
        return
    counts.add_text(message.get("content"))
    counts.add_text(message.get("reasoning_content"))
    _add_tool_calls(counts, message.get("tool_calls"))


def add_choice_chars(counts: CharCounts, obj: object, key: str) -> None:
    if isinstance(obj, dict) and isinstance(obj.get("choices"), list):
        for choice in obj["choices"]:
            if isinstance(choice, dict):
                add_output_chars(counts, choice.get(key))
