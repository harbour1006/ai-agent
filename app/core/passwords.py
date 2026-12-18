"""Shared login identifiers and Argon2id password policy for CLI and web."""

import asyncio
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

# Bound memory used by concurrent password work, independently of the default executor.
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="password")
_hasher = PasswordHasher(type=Type.ID, memory_cost=65536, time_cost=3, parallelism=1)


def normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def validate_identity(username: str, email: str) -> None:
    name, address = normalize(username), normalize(email)
    if not (1 <= len(name) <= 64 and name.isprintable() and "@" not in name):
        raise ValueError("invalid username")
    if not (
        len(address) <= 254 and address.isprintable() and re.fullmatch(r"[^@\s]+@[^@\s]+", address)
    ):
        raise ValueError("invalid email")


async def hash_password(password: str) -> str:
    if not 12 <= len(password) <= 128:
        raise ValueError("password must contain 12 to 128 characters")
    try:
        return await asyncio.get_running_loop().run_in_executor(_workers, _hasher.hash, password)
    except UnicodeEncodeError:
        raise ValueError("invalid password") from None


async def verify_password(password: str, encoded: str | None) -> bool:
    if not 12 <= len(password) <= 128:
        return False
    loop = asyncio.get_running_loop()
    try:
        if encoded is None:
            # Do the same Argon2 work for unknown accounts without a built-in credential.
            await loop.run_in_executor(_workers, _hasher.hash, password)
            return False
        return await loop.run_in_executor(_workers, _hasher.verify, encoded, password)
    except (InvalidHashError, VerificationError, UnicodeEncodeError):
        return False
