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
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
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


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','disabled') AND revision > 0", name="ck_tenant_status"
        ),
        CheckConstraint("NOT legacy_verified OR self_operated", name="ck_tenant_legacy"),
        CheckConstraint(
            "code=lower(code) AND length(code) BETWEEN 3 AND 48", name="ck_tenant_code"
        ),
        Index(
            "ux_single_self",
            "self_operated",
            unique=True,
            postgresql_where=text("self_operated"),
            sqlite_where=text("self_operated"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(48), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="disabled")
    self_operated: Mapped[bool] = mapped_column(default=False)
    legacy_verified: Mapped[bool] = mapped_column(default=False)
    first_admin_id: Mapped[uuid.UUID | None]
    onboarded: Mapped[bool] = mapped_column(default=False)
    revision: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Customer(Base):
    __tablename__ = "customers"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_customer_owner"),
        CheckConstraint(
            f"status IN ('{CUSTOMER_ACTIVE}', '{CUSTOMER_DISABLED}')", name="ck_customers_status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16), default=CUSTOMER_ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    __tablename__ = "users"
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenants.id"), index=True)
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_member_owner",
        ),
        CheckConstraint(
            "(role = 'platform_admin' AND tenant_id IS NULL AND customer_id IS NULL) OR "
            "(role = 'customer' AND tenant_id IS NOT NULL AND customer_id IS NOT NULL) OR "
            "(role IN ('super_admin','operator','finance') AND tenant_id IS NOT NULL "
            "AND customer_id IS NULL)",
            name="ck_users_role_customer",
        ),
        CheckConstraint(
            "status IN ('invited','active','disabled','reset_required')", name="ck_users_status"
        ),
        CheckConstraint(
            "status = 'disabled' OR (status = 'active' AND password_hash IS NOT NULL) OR "
            "(status IN ('invited','reset_required') AND password_hash IS NULL)",
            name="ck_users_password",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    username: Mapped[str]
    username_normalized: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str]
    email_normalized: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str]
    password_hash: Mapped[str | None]
    role: Mapped[str]
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"), index=True)
    status: Mapped[str]
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AdminIdempotencyRecord(Base):
    __tablename__ = "admin_idempotency_records"

    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    action: Mapped[str] = mapped_column(String(32), primary_key=True)
    idempotency_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_digest: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None]


class UserInvitation(Base):
    __tablename__ = "user_invitations"
    first_admin: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    code_digest: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        CheckConstraint("purpose IN ('activate','reset')", name="ck_user_invitations_purpose"),
        Index(
            "ux_user_invitations_pending",
            "user_id",
            "purpose",
            unique=True,
            postgresql_where="used_at IS NULL AND revoked_at IS NULL",
            sqlite_where=text("used_at IS NULL AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    purpose: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerPolicy(Base):
    __tablename__ = "customer_policies"
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_customer_policies_owner",
        ),
        Index("ix_customer_policies_owner", "tenant_id", "customer_id"),
        CheckConstraint(
            "rpm_limit > 0 AND concurrency_limit > 0 AND max_keys > 0 AND revision > 0",
            name="ck_policy_limits",
        ),
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    allowed_models: Mapped[list[str]] = mapped_column(StringList)
    self_service: Mapped[bool]
    rpm_limit: Mapped[int]
    concurrency_limit: Mapped[int]
    max_keys: Mapped[int]
    revision: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    def permits(self, models, rpm, concurrency):
        return (
            rpm <= self.rpm_limit
            and concurrency <= self.concurrency_limit
            and "*" not in models
            and {x.lower() for x in models} <= {x.lower() for x in self.allowed_models}
        )


class ApiKey(Base):
    __tablename__ = "api_keys"
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_api_keys_owner",
        ),
        Index("ix_api_keys_owner", "tenant_id", "customer_id"),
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
    sale_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    cost_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    channel_id: Mapped[str | None] = mapped_column(String(64))
    sent_model: Mapped[str | None] = mapped_column(String(200))
    config_revision: Mapped[int | None] = mapped_column(BigInteger)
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


# --- Balances and ledger (stage 4). Money in integer micro-yuan (1 yuan = 1,000,000). -----------

LEDGER_TOPUP = "topup"
LEDGER_CHARGE = "charge"  # settlement of one request (amount <= 0)
LEDGER_CREDIT = "credit"  # manual top-up (amount > 0)
LEDGER_DEBIT = "debit"  # manual deduction (amount < 0)
LEDGER_REVERSAL = "reversal"  # cancels one earlier entry (opposite amount)

HOLD_HELD = "held"
HOLD_SETTLED = "settled"
HOLD_RELEASED = "released"


class CustomerBalance(Base):
    """balance_micro is the sum of the customer's ledger entries, updated in the same
    transaction as each entry; reserved_micro is the sum of the customer's holds still held."""

    __tablename__ = "customer_balances"
    __table_args__ = (
        CheckConstraint("reserved_micro >= 0", name="ck_customer_balances_reserved_nonneg"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    balance_micro: Mapped[int] = mapped_column(BigInteger)
    reserved_micro: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LedgerEntry(Base):
    """Append-only (a PostgreSQL trigger rejects UPDATE and DELETE)."""

    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint(
            f"entry_type IN ('{LEDGER_CHARGE}', '{LEDGER_CREDIT}', '{LEDGER_DEBIT}', "
            f"'{LEDGER_REVERSAL}', '{LEDGER_TOPUP}')",
            name="ck_ledger_entries_entry_type",
        ),
        CheckConstraint(
            "(entry_type = 'topup' AND topup_order_id IS NOT NULL AND amount_micro > 0 "
            "AND request_id IS NULL AND reverses_entry_id IS NULL) OR "
            "(entry_type <> 'topup' AND topup_order_id IS NULL)",
            name="ck_ledger_entries_topup",
        ),
        Index("ux_ledger_entries_topup_order_id", "topup_order_id", unique=True),
        Index("ix_ledger_entries_customer_created", "customer_id", "created_at"),
        # One charge per request (idempotent settlement); one reversal per entry.
        Index("ux_ledger_entries_request_id", "request_id", unique=True),
        Index("ux_ledger_entries_reverses_entry_id", "reverses_entry_id", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    entry_type: Mapped[str] = mapped_column(String(16))
    amount_micro: Mapped[int] = mapped_column(BigInteger)  # signed: credit > 0, charge < 0
    balance_after_micro: Mapped[int] = mapped_column(BigInteger)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    topup_order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("topup_orders.id"))
    reverses_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ledger_entries.id"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    operator: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TopupOrder(Base):
    __tablename__ = "topup_orders"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'paid', 'closed')", name="ck_topup_orders_status"),
        CheckConstraint(
            "amount_micro BETWEEN 1000000 AND 50000000000 AND amount_micro % 10000 = 0",
            name="ck_topup_orders_amount",
        ),
        CheckConstraint("currency = 'CNY'", name="ck_topup_orders_currency"),
        Index("ux_topup_orders_transaction", "channel", "transaction_id", unique=True),
        Index("ux_topup_orders_idempotency", "customer_id", "idempotency_key", unique=True),
        Index("ix_topup_orders_customer_created", "customer_id", "created_at"),
        Index("ix_topup_orders_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("api_keys.id"))
    amount_micro: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    channel: Mapped[str] = mapped_column(String(32))
    merchant: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    transaction_id: Mapped[str | None] = mapped_column(String(128))
    # Store only the digest, never the caller's Idempotency-Key header.
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MockPaymentTransaction(Base):
    """Independent platform records, including transactions missing from the gateway."""

    __tablename__ = "mock_payment_transactions"
    __table_args__ = (
        Index("ux_mock_payment_transactions_transaction_id", "transaction_id", unique=True),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    amount_micro: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    merchant: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    transaction_id: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentCallback(Base):
    """One audit row per delivery, including duplicate events and unknown orders."""

    __tablename__ = "payment_callbacks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    channel: Mapped[str] = mapped_column(String(32))
    event_id: Mapped[str | None] = mapped_column(String(128))
    order_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    transaction_id: Mapped[str | None] = mapped_column(String(128))
    verified: Mapped[bool] = mapped_column(Boolean)
    result: Mapped[str] = mapped_column(String(128))
    digest: Mapped[str] = mapped_column(String(64))
    fields: Mapped[dict[str, object]] = mapped_column(JSON)


class BalanceHold(Base):
    __tablename__ = "balance_holds"
    __table_args__ = (
        CheckConstraint(
            f"status IN ('{HOLD_HELD}', '{HOLD_SETTLED}', '{HOLD_RELEASED}')",
            name="ck_balance_holds_status",
        ),
        CheckConstraint("amount_micro >= 0", name="ck_balance_holds_amount_nonneg"),
        Index("ix_balance_holds_status_created", "status", "created_at"),
    )

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    amount_micro: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        CheckConstraint("period_start < period_end", name="ck_reconciliation_runs_period"),
        Index("ux_reconciliation_runs_fingerprint", "fingerprint", unique=True),
        Index(
            "ix_reconciliation_runs_period",
            "environment",
            "period_start",
            "period_end",
            "started_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    environment: Mapped[str] = mapped_column(String)
    source_scope: Mapped[str] = mapped_column(String)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_digest: Mapped[str] = mapped_column(String)
    rules_version: Mapped[str] = mapped_column(String)
    fingerprint: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    summary: Mapped[dict[str, object]] = mapped_column(JSON)
    previous_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("reconciliation_runs.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReconciliationFinding(Base):
    __tablename__ = "reconciliation_findings"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('error', 'review')", name="ck_reconciliation_findings_severity"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("reconciliation_runs.id"), index=True)
    finding_type: Mapped[str] = mapped_column(String)
    severity: Mapped[str] = mapped_column(String)
    request_id: Mapped[str | None] = mapped_column(String)
    upstream_request_id: Mapped[str | None] = mapped_column(String)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    key_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    model: Mapped[str | None] = mapped_column(String)
    details: Mapped[dict[str, object]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    """Append-only; details must contain only allowlisted, redacted fields."""

    __tablename__ = "audit_events"
    identity_scope: Mapped[str | None] = mapped_column(String(36))
    __table_args__ = (
        Index("ix_audit_events_object_created", "object_type", "object_id", "created_at"),
        Index("ix_audit_events_operator_created", "operator", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    operator: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    object_type: Mapped[str] = mapped_column(String)
    object_id: Mapped[str] = mapped_column(String)
    result: Mapped[str] = mapped_column(String, default="success")
    details: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)


class UpstreamBalanceSnapshot(Base):
    __tablename__ = "upstream_balance_snapshots"
    __table_args__ = (
        Index("ix_upstream_balance_snapshots_account_observed", "account", "observed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    account: Mapped[str] = mapped_column(String)
    balance_micro: Mapped[int] = mapped_column(BigInteger)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    operator: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Revision:
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ModelChannel(Revision, Base):
    __tablename__ = "model_channels"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str]
    endpoint: Mapped[str]
    account: Mapped[str]
    enabled: Mapped[bool]


class GateGroup(Revision, Base):
    __tablename__ = "model_gate_groups"
    account: Mapped[str] = mapped_column(primary_key=True)
    group: Mapped[str] = mapped_column(primary_key=True)
    capacity: Mapped[int]
    __table_args__ = (CheckConstraint("capacity BETWEEN 1 AND 40"),)


class PriceVersion(Base):
    __tablename__ = "model_price_versions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    model_id: Mapped[uuid.UUID]
    kind: Mapped[str]
    version: Mapped[int]
    input: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    cached: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    output: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    operator: Mapped[str]
    reason: Mapped[str]
    __table_args__ = (
        UniqueConstraint("model_id", "kind", "version"),
        UniqueConstraint("model_id", "kind", "id"),
        CheckConstraint(
            "kind IN ('sale','cost') AND version>0 AND input>=cached AND cached>=0 AND output>=0 "
            "AND (kind='cost' OR (cached>0 AND output>0))"
        ),
    )


class GatewayModel(Revision, Base):
    __tablename__ = "gateway_models"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(200))
    normalized: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str]
    channel_id: Mapped[str] = mapped_column(ForeignKey("model_channels.id"))
    upstream_model: Mapped[str]
    account: Mapped[str]
    gate_group: Mapped[str]
    default_max_tokens: Mapped[int]
    published: Mapped[bool]
    sale_kind: Mapped[str] = mapped_column(default="sale")
    cost_kind: Mapped[str] = mapped_column(default="cost")
    sale_id: Mapped[uuid.UUID]
    cost_id: Mapped[uuid.UUID]
    __table_args__ = (
        CheckConstraint(
            "normalized=lower(public_id) AND sale_kind='sale' AND cost_kind='cost' "
            "AND default_max_tokens BETWEEN 1 AND 393216"
        ),
        ForeignKeyConstraint(
            ["account", "gate_group"], ["model_gate_groups.account", "model_gate_groups.group"]
        ),
        *(
            ForeignKeyConstraint(
                ["id", k + "_kind", k + "_id"],
                [
                    "model_price_versions.model_id",
                    "model_price_versions.kind",
                    "model_price_versions.id",
                ],
            )
            for k in ("sale", "cost")
        ),
    )


class PurchasePermit(Base):
    """One verified physical user, one immutable owner and one approved Flash pool."""

    __tablename__ = "purchase_permits"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    subject: Mapped[uuid.UUID] = mapped_column(unique=True)
    alias: Mapped[str] = mapped_column(String(64))
    max_capacity: Mapped[int]
    ceiling: Mapped[int]
    capacity: Mapped[int]
    permitted: Mapped[bool] = mapped_column(default=True)
    enabled: Mapped[bool] = mapped_column(default=False)
    subscribed: Mapped[bool] = mapped_column(default=False)
    revision: Mapped[int] = mapped_column(default=1)
    generation: Mapped[int] = mapped_column(default=1)
    __table_args__ = (
        CheckConstraint(
            "capacity BETWEEN 1 AND 40 AND ceiling BETWEEN 1 AND max_capacity "
            "AND max_capacity BETWEEN 1 AND 40 AND revision>0 AND generation>0",
            name="ck_purchase_limit",
        ),
    )


class CredentialRef(Base):
    __tablename__ = "credential_refs"
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("purchase_permits.tenant_id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    slot: Mapped[uuid.UUID] = mapped_column(unique=True)
    __table_args__ = (CheckConstraint("version>0", name="ck_ref_version"),)


class PurchaseBinding(Base):
    __tablename__ = "purchase_bindings"
    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    version: Mapped[int]
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "version"], ["credential_refs.tenant_id", "credential_refs.version"]
        ),
    )


class TenantDirectory(Base):
    __tablename__ = "tenant_directories"
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("purchase_permits.tenant_id"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(default=1)


class TenantModel(Base):
    __tablename__ = "tenant_models"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant_directories.tenant_id"))
    public_id: Mapped[str] = mapped_column(String(200))
    normalized: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(200))
    default_max_tokens: Mapped[int]
    published: Mapped[bool] = mapped_column(default=False)
    generation: Mapped[int] = mapped_column(default=1)
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "normalized"),
        CheckConstraint("normalized=lower(public_id) AND default_max_tokens BETWEEN 1 AND 393216"),
    )


class TenantPrice(Base):
    __tablename__ = "tenant_prices"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    model_id: Mapped[uuid.UUID]
    kind: Mapped[str]
    version: Mapped[int]
    input: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    cached: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    output: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    reason: Mapped[str]
    operator: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "model_id"], ["tenant_models.tenant_id", "tenant_models.id"]
        ),
        UniqueConstraint("model_id", "kind", "version"),
        CheckConstraint(
            "kind IN ('sale','cost') AND version>0 AND input>=cached AND cached>=0 AND output>=0 "
            "AND (kind='cost' OR (cached>0 AND output>0))"
        ),
    )


class TestGrant(Base):
    __test__ = False
    __tablename__ = "exercise_grants"
    epoch: Mapped[int] = mapped_column(default=1)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_policies.customer_id"), primary_key=True
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant_directories.tenant_id"))
    revision: Mapped[int]
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        UniqueConstraint("tenant_id", "customer_id"),
    )


class ExerciseKey(Base):
    __tablename__ = "exercise_keys"
    key_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("api_keys.id"), primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    customer_id: Mapped[uuid.UUID]
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["exercise_grants.tenant_id", "exercise_grants.customer_id"],
        ),
    )


class OperatingScope(Base):
    __tablename__ = "operating_scopes"
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("purchase_permits.tenant_id"), primary_key=True
    )
    subject: Mapped[uuid.UUID] = mapped_column(unique=True)
    __table_args__ = (UniqueConstraint("tenant_id", "subject"),)


class Merchant(Base):
    __tablename__ = "mock_merchants"
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("operating_scopes.tenant_id"), primary_key=True
    )
    identity: Mapped[str] = mapped_column(String(128), unique=True)
    version: Mapped[int]
    __table_args__ = (CheckConstraint("version>0"),)


class FundsGrant(Base):
    __tablename__ = "funds_grants"
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_policies.customer_id"), primary_key=True
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("operating_scopes.tenant_id"))
    revision: Mapped[int]
    epoch: Mapped[int] = mapped_column(default=1)
    allow_balance: Mapped[bool] = mapped_column(default=False)
    allow_topup: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        UniqueConstraint("tenant_id", "customer_id"),
    )


class OperatingKey(Base):
    __tablename__ = "operating_keys"
    key_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("api_keys.id"), primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    customer_id: Mapped[uuid.UUID]
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["funds_grants.tenant_id", "funds_grants.customer_id"]
        ),
    )


class RequestScope(Base):
    __tablename__ = "request_scopes"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    subject: Mapped[uuid.UUID]
    customer_id: Mapped[uuid.UUID]
    key_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("api_keys.id"))
    snapshot: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        ForeignKeyConstraint(
            ["tenant_id", "subject"], ["operating_scopes.tenant_id", "operating_scopes.subject"]
        ),
    )


class OrderScope(Base):
    __tablename__ = "order_scopes"
    order_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mock_merchants.tenant_id"))
    customer_id: Mapped[uuid.UUID]
    merchant: Mapped[str] = mapped_column(String(128))
    version: Mapped[int]
    origin: Mapped[str] = mapped_column(String(16))
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]),
        CheckConstraint("origin IN ('api','web','cli','legacy') AND version>0"),
    )


class RunScope(Base):
    __tablename__ = "run_scopes"
    run_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    subject: Mapped[uuid.UUID]
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subject"], ["operating_scopes.tenant_id", "operating_scopes.subject"]
        ),
        Index("ix_run_scope_owner", "tenant_id", "subject"),
    )


class SnapshotScope(Base):
    __tablename__ = "snapshot_scopes"
    snapshot_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID]
    subject: Mapped[uuid.UUID]
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subject"], ["operating_scopes.tenant_id", "operating_scopes.subject"]
        ),
        Index("ix_snapshot_scope_owner", "tenant_id", "subject"),
    )


class Dispatch(Base):
    """One-way send boundary: lacking this row proves the EF hold never left the gateway."""

    __tablename__ = "request_dispatches"
    request_id: Mapped[str] = mapped_column(
        ForeignKey("request_scopes.request_id"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
