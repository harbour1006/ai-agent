"""Customer API keys: ``gw-`` + 32 URL-safe random characters (STAGE-2-TASKS.md).

Only the SHA-256 hash, the first 8 characters and the last 4 are stored.
"""

import hashlib
import secrets
from dataclasses import dataclass

KEY_PREFIX = "gw-"
_RANDOM_CHARS = 32


@dataclass(frozen=True)
class NewKey:
    plaintext: str  # shown once at creation, never stored or logged
    key_hash: str
    prefix: str
    last4: str


def hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_key() -> NewKey:
    # token_urlsafe(24) yields exactly 32 URL-safe characters (192 bits).
    plaintext = KEY_PREFIX + secrets.token_urlsafe(24)
    assert len(plaintext) == len(KEY_PREFIX) + _RANDOM_CHARS
    return NewKey(plaintext, hash_key(plaintext), plaintext[:8], plaintext[-4:])
