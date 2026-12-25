"""Alerts for problems with our own upstream account or configuration.

Always an ERROR log line (the access log already carries the tag). If ALERT_WEBHOOK_URL is set,
a WeCom (企业微信) robot text message is also sent in the background: never blocks or fails the
request, at most one message per tag per ``dedup_seconds``. The webhook URL embeds a token and
is never logged.
"""

import asyncio
import logging
import time
from collections.abc import Callable

import httpx
from pydantic import SecretStr

from app.core.errors import (
    TAG_UPSTREAM_ACCOUNT_ISSUE,
    TAG_UPSTREAM_CONFIG_ERROR,
    TAG_UPSTREAM_QUOTA_EXHAUSTED,
)

ALERT_TAGS = frozenset(
    {TAG_UPSTREAM_ACCOUNT_ISSUE, TAG_UPSTREAM_QUOTA_EXHAUSTED, TAG_UPSTREAM_CONFIG_ERROR}
)

logger = logging.getLogger("gateway.alert")


class ScopedAlerts:
    def __init__(self, alerter, owner):
        self.alerter = alerter
        self.owner = str(owner)

    def notify(self, tag, fields):
        self.alerter.notify(tag, {**fields, "tenant_id": self.owner})


class Alerter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        webhook_url: SecretStr | None,
        dedup_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._webhook_url = webhook_url
        self._dedup_seconds = dedup_seconds
        self._clock = clock
        self._last_sent: dict[str, float] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def scoped(self, owner):
        return ScopedAlerts(self, owner)

    def notify(self, tag: str, fields: dict[str, object]) -> None:
        """Fire-and-forget. ``fields`` must not contain secrets, prompts or upstream text."""
        logger.error("alert", extra={"fields": {"tag": tag, **fields}})
        if self._webhook_url is None:
            return
        now = self._clock()
        dedup = tag + ":" + str(fields.get("tenant_id", ""))
        last = self._last_sent.get(dedup)
        if last is not None and now - last < self._dedup_seconds:
            return
        self._last_sent[dedup] = now
        task = asyncio.get_running_loop().create_task(self._send(tag, fields))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, tag: str, fields: dict[str, object]) -> None:
        assert self._webhook_url is not None
        lines = [f"[模型网关告警] {tag}"] + [f"{k}: {v}" for k, v in fields.items()]
        payload = {"msgtype": "text", "text": {"content": "\n".join(lines)}}
        try:
            response = await self._client.post(
                self._webhook_url.get_secret_value(), json=payload, timeout=5.0
            )
            response.raise_for_status()
        except Exception as exc:
            # Exception type only: messages may contain the webhook URL.
            logger.warning(
                "alert_webhook_failed",
                extra={"fields": {"tag": tag, "exc_type": type(exc).__name__}},
            )

    async def drain(self) -> None:
        """Short-lived CLI processes must await delivery before closing the client."""
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def aclose(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
