"""Manual upstream observations; never touch customer balances or settlement."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import load_models
from app.core import report_scope
from app.core.audit import validate_operator
from app.core.margin import UsageTotals, usage_totals, utc
from app.core.tenancy import business_audit_scope
from app.db.models import AuditEvent, SnapshotScope, UpstreamBalanceSnapshot


def validate_account(account: str, models_file: Path) -> None:
    if {m.upstream_account for m in load_models(models_file)} != {account}:
        raise ValueError("upstream balance requires a single matching configured account")


async def record_snapshot(
    session: AsyncSession,
    account: str,
    balance_micro: int,
    observed_at: datetime,
    operator: str,
    source: str = "cli",
) -> UUID:
    operator = validate_operator(operator)
    if not 0 <= balance_micro < 2**63:
        raise ValueError("invalid snapshot balance")
    if observed_at.utcoffset() is None or observed_at > datetime.now(UTC):
        raise ValueError("snapshot time must include a UTC offset and not be in the future")
    snapshot = UpstreamBalanceSnapshot(
        account=account,
        balance_micro=balance_micro,
        observed_at=utc(observed_at),
        operator=operator,
    )
    scope = await report_scope.verified(session)
    if scope:
        from uuid import uuid4

        if account != "default":
            raise ValueError("unapproved account")
        snapshot.id = uuid4()
        session.add(
            SnapshotScope(tenant_id=scope.tenant_id, subject=scope.subject, snapshot_id=snapshot.id)
        )
        await session.flush()
    session.add(snapshot)
    await session.flush()
    session.add(
        AuditEvent(
            identity_scope=business_audit_scope(session),
            operator=operator,
            action="upstream.snapshot",
            object_type="upstream_balance_snapshot",
            object_id=str(snapshot.id),
            details={
                "account": account,
                "observed_at": snapshot.observed_at.isoformat(),
                "balance_micro": balance_micro,
                "source": source,
            },
        )
    )
    return snapshot.id


@dataclass(frozen=True)
class BalanceEstimate:
    as_of: datetime
    observed_at: datetime | None
    balance_micro: int | None
    usage: UsageTotals

    @property
    def remaining(self) -> Decimal | None:
        if self.balance_micro is None:
            return None
        # With missing costs this is only an upper bound based on known usage.
        return Decimal(self.balance_micro) / 1_000_000 - self.usage.known_cost


async def estimate_balance(session: AsyncSession, account: str, as_of: datetime) -> BalanceEstimate:
    s = UpstreamBalanceSnapshot
    latest = await session.scalar(
        select(s)
        .where(*report_scope.snapshots(s.id), s.account == account, s.observed_at <= as_of)
        .order_by(s.observed_at.desc(), s.created_at.desc(), s.id.desc())
        .limit(1)
    )
    start = utc(latest.observed_at) if latest else None
    usage = await usage_totals(session, start, as_of, procurement=True)
    return BalanceEstimate(as_of, start, latest.balance_micro if latest else None, usage)
