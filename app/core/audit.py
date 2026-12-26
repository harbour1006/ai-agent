"""Operation audit. Callers supply only explicit, non-sensitive summary fields."""

import re
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.keys import KEY_PREFIX
from app.core.tenancy import business_audit_scope
from app.db.models import AuditEvent


def validate_operator(value: str) -> str:
    value = value.strip()
    if (
        not value
        or len(value) > 200
        or not re.fullmatch(r"[\w.@+-]+", value)
        or re.search(rf"{KEY_PREFIX}[A-Za-z0-9_-]{{32}}", value)
    ):
        raise ValueError("invalid operator identifier")
    return value


def record_audit(
    session: AsyncSession,
    operator: str,
    action: str,
    object_type: str,
    object_id: UUID | str,
    details: dict | None = None,
    *,
    result: str = "success",
) -> None:
    """Join the caller's transaction; never open a session or commit separately."""
    scope = session.info.get("identity_scope")
    if scope is None and action in {
        "customer.create",
        "customer.enable",
        "customer.disable",
        "key.issue",
        "key.revoke",
        "key.update",
        "balance.credit",
        "balance.debit",
        "ledger.reverse",
        "topup.create",
        "reconcile.review",
        "reconcile.run",
        "reconcile.reuse",
    }:
        scope = business_audit_scope(session)
    session.add(
        AuditEvent(
            identity_scope=scope,
            operator=validate_operator(operator),
            action=action,
            object_type=object_type,
            object_id=str(object_id),
            result=result,
            details=details or {},
        )
    )


async def list_audit(
    session: AsyncSession,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    operator: str | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
) -> Sequence[AuditEvent]:
    from app.core.tenancy import operating_owner, verified

    owner = operating_owner.get() or await verified(session)
    if not owner:
        return []
    query = select(AuditEvent).where(AuditEvent.identity_scope == str(owner))
    if start is not None:
        query = query.where(AuditEvent.created_at >= start)
    if end is not None:
        query = query.where(AuditEvent.created_at < end)
    if operator is not None:
        query = query.where(AuditEvent.operator == operator)
    if object_type is not None:
        query = query.where(AuditEvent.object_type == object_type)
    if object_id is not None:
        query = query.where(AuditEvent.object_id == object_id)
    return (
        await session.scalars(query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()))
    ).all()
