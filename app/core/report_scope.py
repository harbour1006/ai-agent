"""EF report predicates; enrollment is immutable and one physical subject per owner."""

from sqlalchemy import select

from app.core.tenancy import operating_owner, tenant_scope
from app.db.models import Customer, OperatingScope, RequestScope, RunScope, SnapshotScope


def legacy_only():
    # A missing task binding cannot expose EF rows, even on a fresh DB session.
    return ~select(OperatingScope.tenant_id).correlate(None).exists()


def companies(column):
    owner = operating_owner.get()
    if owner is None:
        return (legacy_only(),)  # old single-owner reporting only
    return (column.in_(select(Customer.id).where(Customer.tenant_id == owner).correlate(None)),)


def requests(column):
    owner = operating_owner.get()
    if owner is None:
        return (legacy_only(),)
    return (
        column.in_(
            select(RequestScope.request_id).where(RequestScope.tenant_id == owner).correlate(None)
        ),
    )


def batches(column):
    owner = operating_owner.get()
    if owner is None:
        return (legacy_only(),)
    return (column.in_(select(RunScope.run_id).where(RunScope.tenant_id == owner)),)


def snapshots(column):
    owner = operating_owner.get()
    if owner is None:
        return (legacy_only(),)
    return (column.in_(select(SnapshotScope.snapshot_id).where(SnapshotScope.tenant_id == owner)),)


async def verified(db):
    owner = operating_owner.get()
    if owner is None:
        if db.info.get("operating"):
            raise ValueError("missing scope")
        return None
    scope = await db.get(OperatingScope, owner)
    if not scope or not await db.scalar(tenant_scope(owner).with_for_update(read=True)):
        raise ValueError("invalid scope")
    db.info["identity_scope"] = str(owner)
    return scope
