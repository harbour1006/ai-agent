"""Tables (STAGE-2-TASKS.md, minimal set). Times are stored in UTC."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# PostgreSQL text[]; JSON on SQLite (test fallback only, see docs/DECISIONS.md).
StringList = ARRAY(Text).with_variant(JSON(), "sqlite")

CUSTOMER_ACTIVE = "active"
CUSTOMER_DISABLED = "disabled"
KEY_ACTIVE = "active"
KEY_REVOKED = "revoked"


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            f"status IN ('{CUSTOMER_ACTIVE}', '{CUSTOMER_DISABLED}')", name="ck_customers_status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16), default=CUSTOMER_ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(f"status IN ('{KEY_ACTIVE}', '{KEY_REVOKED}')", name="ck_api_keys_status"),
        CheckConstraint("rpm_limit > 0", name="ck_api_keys_rpm_limit_positive"),
        CheckConstraint("concurrency_limit > 0", name="ck_api_keys_concurrency_limit_positive"),
        Index("ux_api_keys_key_hash", "key_hash", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    key_prefix: Mapped[str] = mapped_column(String(8))
    key_last4: Mapped[str] = mapped_column(String(4))
    # SHA-256 hex of the full key; the plaintext is never stored.
    key_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=KEY_ACTIVE)
    # Public model ids; "*" allows every configured model; empty allows none.
    allowed_models: Mapped[list[str]] = mapped_column(StringList)
    rpm_limit: Mapped[int] = mapped_column(Integer)
    concurrency_limit: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


USAGE_UPSTREAM = "upstream"
USAGE_ESTIMATED = "estimated"
USAGE_NONE = "none"

# Prices: yuan per million tokens. Amounts: yuan, 8 decimals (docs/DECISIONS.md D-031).
Price = Numeric(12, 6)
Amount = Numeric(20, 8)


class UsageRecord(Base):
    """One row per request that entered forwarding (STAGE-3-TASKS.md). No prompts or outputs."""

    __tablename__ = "usage_records"
    __table_args__ = (
        CheckConstraint(
            f"usage_source IN ('{USAGE_UPSTREAM}', '{USAGE_ESTIMATED}', '{USAGE_NONE}')",
            name="ck_usage_records_usage_source",
        ),
        Index("ux_usage_records_request_id", "request_id", unique=True),
        Index("ix_usage_records_customer_started", "customer_id", "started_at"),
        Index("ix_usage_records_upstream_request_id", "upstream_request_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    request_id: Mapped[str] = mapped_column(String(64))
    # Raw upstream x-request-id (= requestId of the upstream usage detail, UPSTREAM_NOTES E1).
    upstream_request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    key_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("api_keys.id"))
    model: Mapped[str] = mapped_column(String(200))  # as requested by the client
    upstream_model_reported: Mapped[str | None] = mapped_column(String(200), nullable=True)
    stream: Mapped[bool] = mapped_column(Boolean)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(40))
    prompt_tokens: Mapped[int] = mapped_column(BigInteger)
    cached_tokens: Mapped[int] = mapped_column(BigInteger)
    completion_tokens: Mapped[int] = mapped_column(BigInteger)
    reasoning_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    usage_source: Mapped[str] = mapped_column(String(16))
    price_input: Mapped[Decimal] = mapped_column(Price)
    price_cached: Mapped[Decimal] = mapped_column(Price)
    price_output: Mapped[Decimal] = mapped_column(Price)
    amount: Mapped[Decimal] = mapped_column(Amount)
    cost_input: Mapped[Decimal] = mapped_column(Price)
    cost_cached: Mapped[Decimal] = mapped_column(Price)
    cost_output: Mapped[Decimal] = mapped_column(Price)
    cost_amount: Mapped[Decimal] = mapped_column(Amount)
    needs_reconcile: Mapped[bool] = mapped_column(Boolean)
