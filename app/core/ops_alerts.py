"""Only aggregate fields can leave the operations CLI."""

import httpx

from app.config import OperationsSettings
from app.core.alerts import Alerter


async def send_alert(settings: OperationsSettings, tag: str, fields: dict) -> None:
    safe = {
        k: v for k, v in fields.items() if k in {"run_id", "date", "count", "types", "environment"}
    }
    from app.core.tenancy import operating_owner

    if owner := operating_owner.get():
        safe["tenant_id"] = str(owner)
    async with httpx.AsyncClient(trust_env=False) as client:
        sender = Alerter(client, settings.alert_webhook_url, 0)
        sender.notify(tag, safe)
        await sender.drain()
