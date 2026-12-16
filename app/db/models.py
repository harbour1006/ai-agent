"""Tables (STAGE-2-TASKS.md, minimal set). Times are stored in UTC."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
