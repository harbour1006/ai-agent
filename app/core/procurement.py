"""Offline approvals and a loopback-only Flash adapter. Never look up user-supplied env names."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core import catalog, tenancy
from app.core.audit import record_audit
from app.db.models import CredentialRef, PurchaseBinding, PurchasePermit, Tenant, TenantDirectory


class Registration(BaseModel, extra="forbid"):
    tenant_id: UUID
    subject: UUID
    alias: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")
    ceiling: int = Field(strict=True, ge=1, le=40)
    slots: list[UUID] = Field(min_length=1, max_length=32)
    model: str
    purpose: str
    endpoint: str


async def register(db, grant, operator, *, approval=None):
    """Called under an exclusive admin lock by the local approval tool only."""
    t = await db.get(Tenant, grant.tenant_id, with_for_update=True)
    if (
        not t
        or not t.onboarded
        or grant.model != catalog.FLASH
        or grant.purpose != "inference"
        or grant.endpoint != "local-fake"
        or grant.alias.startswith("gw-")
        or len(set(grant.slots)) != len(grant.slots)
    ):
        raise ValueError
    if approval:
        from app.db.models import AuditEvent

        existing = await db.get(PurchasePermit, t.id)
        if existing:
            receipt = await db.scalar(
                select(AuditEvent.details).where(
                    AuditEvent.identity_scope == "platform",
                    AuditEvent.action == "purchase.approve",
                    AuditEvent.object_id == str(t.id),
                )
            )
            if (
                existing.subject == grant.subject
                and receipt
                and receipt.get("approval") == approval
            ):
                return "already_registered"
            raise ValueError
    db.add(
        PurchasePermit(
            tenant_id=t.id,
            subject=grant.subject,
            alias=grant.alias,
            max_capacity=grant.ceiling,
            ceiling=grant.ceiling,
            capacity=min(32, grant.ceiling),
        )
    )
    await db.flush()
    for version, slot in enumerate(grant.slots, 1):
        db.add(CredentialRef(tenant_id=t.id, version=version, slot=slot))
    if not t.self_operated:
        db.add(TenantDirectory(tenant_id=t.id))
    db.info["identity_scope"] = "platform"
    record_audit(
        db,
        operator,
        "purchase.approve",
        "tenant",
        t.id,
        {"ceiling": grant.ceiling, "approval": approval},
    )
    await db.flush()
    return "registered"


@dataclass(frozen=True)
class Resolver:
    url: str
    limit: int
    secrets: dict = field(repr=False)

    @classmethod
    def load(cls, settings):
        if os.environ.get("MT_C_EXERCISE") != "1":
            return None
        url = make_url(settings.database_url.get_secret_value())
        if not (
            tenancy.isolated(url)
            and Path(url.database).stem.endswith("_test")
            and settings.app_env == "test"
            and settings.model_config_source == "database"
            and not settings.alert_webhook_url
            and catalog.endpoint(settings)[0] == "fake"
            and urlsplit(settings.model_fake_url).port
        ):
            raise ValueError("invalid isolated environment")
        secrets = {}
        seen = {s.get_secret_value().strip() for s in settings.upstream_keys().values()}
        try:
            rows = json.loads(
                os.environ.get("MT_C_INFERENCE", "[]"), object_pairs_hook=tenancy._unique
            )
            if not isinstance(rows, list):
                raise ValueError
            for row in rows:
                if (
                    set(row) != {"tenant", "subject", "slot", "version", "purpose", "secret"}
                    or row["purpose"] != "inference"
                ):
                    raise ValueError
                value = row["secret"]
                if (
                    not isinstance(value, str)
                    or not value.isascii()
                    or not value.isprintable()
                    or not value.strip()
                    or " " in value
                    or value in seen
                    or type(row["version"]) is not int
                ):
                    raise ValueError
                ref = (UUID(row["tenant"]), UUID(row["subject"]), UUID(row["slot"]), row["version"])
                if ref in secrets:
                    raise ValueError
                seen.add(value)
                secrets[ref] = SecretStr(value)
        except (ValueError, TypeError, AttributeError, RecursionError):
            raise ValueError("invalid rehearsal credentials") from None
        return cls(settings.model_fake_url, settings.model_gate_limit, secrets)

    def credential(self, permit, ref):
        if ref is not None and ref.tenant_id == permit.tenant_id:
            return self.secrets.get((permit.tenant_id, permit.subject, ref.slot, ref.version))
        return None

    def capacity(self, p):
        return min(p.ceiling, p.capacity, p.max_capacity, self.limit, 40)

    @staticmethod
    def pool(p):
        return f"moma-{p.subject.hex}:{catalog.FLASH}"

    async def resolve(self, db, tenant_id):
        row = (
            await db.execute(
                select(PurchasePermit, CredentialRef)
                .select_from(PurchasePermit)
                .join(Tenant, Tenant.id == PurchasePermit.tenant_id)
                .join(PurchaseBinding, PurchaseBinding.tenant_id == Tenant.id)
                .join(
                    CredentialRef,
                    (CredentialRef.tenant_id == Tenant.id)
                    & (CredentialRef.version == PurchaseBinding.version),
                )
                .where(
                    Tenant.id == tenant_id,
                    Tenant.onboarded,
                    Tenant.status == "active",
                    PurchasePermit.permitted,
                    PurchasePermit.enabled,
                    PurchasePermit.subscribed,
                )
            )
        ).one_or_none()
        if not row or not self.credential(*row):
            raise catalog.unavailable()
        return row
