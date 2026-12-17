"""balances, append-only ledger, holds

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPEND_ONLY_FUNCTION = """
CREATE FUNCTION ledger_entries_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only: % is not allowed', TG_OP;
END;
$$ LANGUAGE plpgsql
"""
_APPEND_ONLY_TRIGGER = """
CREATE TRIGGER ledger_entries_append_only
BEFORE UPDATE OR DELETE ON ledger_entries
FOR EACH ROW EXECUTE FUNCTION ledger_entries_append_only()
"""


def upgrade() -> None:
    op.create_table(
        "customer_balances",
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), primary_key=True),
        sa.Column("balance_micro", sa.BigInteger(), nullable=False),
        sa.Column("reserved_micro", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("reserved_micro >= 0", name="ck_customer_balances_reserved_nonneg"),
    )
    op.create_table(
        "ledger_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("entry_type", sa.String(16), nullable=False),
        sa.Column("amount_micro", sa.BigInteger(), nullable=False),
        sa.Column("balance_after_micro", sa.BigInteger(), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column(
            "reverses_entry_id", sa.Uuid(), sa.ForeignKey("ledger_entries.id"), nullable=True
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("operator", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('charge', 'credit', 'debit', 'reversal')",
            name="ck_ledger_entries_entry_type",
        ),
    )
    op.create_index(
        "ix_ledger_entries_customer_created", "ledger_entries", ["customer_id", "created_at"]
    )
    op.create_index("ux_ledger_entries_request_id", "ledger_entries", ["request_id"], unique=True)
    op.create_index(
        "ux_ledger_entries_reverses_entry_id",
        "ledger_entries",
        ["reverses_entry_id"],
        unique=True,
    )
    op.create_table(
        "balance_holds",
        sa.Column("request_id", sa.String(64), primary_key=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("amount_micro", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('held', 'settled', 'released')", name="ck_balance_holds_status"
        ),
        sa.CheckConstraint("amount_micro >= 0", name="ck_balance_holds_amount_nonneg"),
    )
    op.create_index("ix_balance_holds_status_created", "balance_holds", ["status", "created_at"])
    # Every existing customer gets an account with balance 0; earlier usage is not charged.
    op.execute(
        sa.text(
            "INSERT INTO customer_balances (customer_id, balance_micro, reserved_micro, "
            "updated_at) SELECT id, 0, 0, CURRENT_TIMESTAMP FROM customers"
        )
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(_APPEND_ONLY_FUNCTION)
        op.execute(_APPEND_ONLY_TRIGGER)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS ledger_entries_append_only ON ledger_entries")
        op.execute("DROP FUNCTION IF EXISTS ledger_entries_append_only()")
    op.drop_index("ix_balance_holds_status_created", table_name="balance_holds")
    op.drop_table("balance_holds")
    op.drop_index("ux_ledger_entries_reverses_entry_id", table_name="ledger_entries")
    op.drop_index("ux_ledger_entries_request_id", table_name="ledger_entries")
    op.drop_index("ix_ledger_entries_customer_created", table_name="ledger_entries")
    op.drop_table("ledger_entries")
    op.drop_table("customer_balances")
