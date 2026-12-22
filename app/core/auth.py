"""Customer API key authentication (STAGE-2-TASKS.md T2.3).

- Looked up by SHA-256 hash on every request, no cache: revocation is immediate.
- Missing, malformed, unknown, revoked keys and disabled customers all get the same 401.
- api_keys.last_used_at is written at most once per interval per key.
"""

import hmac
import logging
import time
import uuid
from collections.abc import Callable

from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers

from app.core.alerts import Alerter
from app.core.errors import GatewayError
from app.core.keys import hash_key
from app.db.repo import Principal, Repository

logger = logging.getLogger("gateway.auth")


def invalid_api_key() -> GatewayError:
    return GatewayError(
        401,
        "Incorrect API key provided. Provide a valid key as 'Authorization: Bearer <API_KEY>'.",
        "invalid_request_error",
        "invalid_api_key",
    )


def bearer_token(headers: Headers) -> str:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


class Authenticator:
    def __init__(
        self,
        repo: Repository,
        last_used_interval: float,
        clock: Callable[[], float] = time.monotonic,
        *,
        alerter: Alerter | None = None,
    ) -> None:
        self._repo = repo
        self._alerter = alerter
        self._interval = last_used_interval
        self._clock = clock
        self._last_touch: dict[uuid.UUID, float] = {}

    async def authenticate(self, headers: Headers) -> Principal:
        token = bearer_token(headers)
        # Hash even empty / malformed tokens so every failure takes the same path.
        digest = hash_key(token)
        principal = await self.lookup(digest) if token else None
        if principal is None or not hmac.compare_digest(principal.key_hash, digest):
            raise invalid_api_key()
        await self._touch(principal.key_id)
        return principal

    async def lookup(self, digest: str) -> Principal | None:
        try:
            return await self._repo.find_principal(digest)
        except (SQLAlchemyError, ValueError, TypeError):
            if self._alerter:
                self._alerter.notify("customer_policy_unavailable", {})
            else:
                logger.error("customer_policy_unavailable")
            raise GatewayError(
                503, "Service temporarily unavailable.", "server_error", "policy_unavailable"
            ) from None

    async def _touch(self, key_id: uuid.UUID) -> None:
        now = self._clock()
        last = self._last_touch.get(key_id)
        if last is not None and now - last < self._interval:
            return
        self._last_touch[key_id] = now
        try:
            await self._repo.touch_last_used(key_id)
        except Exception as exc:  # bookkeeping only: never fail the request
            logger.warning(
                "last_used_update_failed", extra={"fields": {"exc_type": type(exc).__name__}}
            )
