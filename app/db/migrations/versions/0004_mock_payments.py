"""Mock payments and idempotent top-up ledger entries."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topup_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=True),
        sa.Column("amount_micro", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("merchant", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("transaction_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("currency = 'CNY'", name="ck_topup_orders_currency"),
        sa.CheckConstraint(
            "status IN ('pending', 'paid', 'closed')", name="ck_topup_orders_status"
        ),
        sa.CheckConstraint(
            "amount_micro BETWEEN 1000000 AND 50000000000 AND amount_micro % 10000 = 0",
            name="ck_topup_orders_amount",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customers.id"],
        ),
        sa.ForeignKeyConstraint(
            ["key_id"],
            ["api_keys.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_topup_orders_customer_created",
        "topup_orders",
        ["customer_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_topup_orders_status_created", "topup_orders", ["status", "created_at"], unique=False
    )
    op.create_index(
        "ux_topup_orders_idempotency",
        "topup_orders",
        ["customer_id", "idempotency_key"],
        unique=True,
    )
    op.create_index(
        "ux_topup_orders_transaction", "topup_orders", ["channel", "transaction_id"], unique=True
    )
    op.create_table(
        "mock_payment_transactions",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("amount_micro", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("merchant", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("transaction_id", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("order_id"),
    )
    op.create_index(
        "ux_mock_payment_transactions_transaction_id",
        "mock_payment_transactions",
        ["transaction_id"],
        unique=True,
    )
    op.create_table(
        "payment_callbacks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=True),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("transaction_id", sa.String(length=128), nullable=True),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("result", sa.String(length=128), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            CREATE FUNCTION payment_callbacks_append_only() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'payment_callbacks is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        op.execute("""
            CREATE TRIGGER payment_callbacks_append_only
            BEFORE UPDATE OR DELETE ON payment_callbacks
            FOR EACH ROW EXECUTE FUNCTION payment_callbacks_append_only()
        """)

    # Only SQLite rebuilds this table. PostgreSQL keeps its append-only trigger in place.
    with op.batch_alter_table("ledger_entries") as batch:
        batch.add_column(sa.Column("topup_order_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_ledger_entries_topup_order", "topup_orders", ["topup_order_id"], ["id"]
        )
        batch.create_index("ux_ledger_entries_topup_order_id", ["topup_order_id"], unique=True)
        batch.drop_constraint("ck_ledger_entries_entry_type", type_="check")
        batch.create_check_constraint(
            "ck_ledger_entries_entry_type",
            "entry_type IN ('charge', 'credit', 'debit', 'reversal', 'topup')",
        )
        batch.create_check_constraint(
            "ck_ledger_entries_topup",
            "(entry_type = 'topup' AND topup_order_id IS NOT NULL AND amount_micro > 0 "
            "AND request_id IS NULL AND reverses_entry_id IS NULL) OR "
            "(entry_type <> 'topup' AND topup_order_id IS NULL)",
        )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM ledger_entries WHERE entry_type = 'topup' LIMIT 1")
    ):
        raise RuntimeError("Cannot downgrade with topup ledger entries")

    with op.batch_alter_table("ledger_entries") as batch:
        batch.drop_constraint("ck_ledger_entries_topup", type_="check")
        batch.drop_constraint("ck_ledger_entries_entry_type", type_="check")
        batch.create_check_constraint(
            "ck_ledger_entries_entry_type",
            "entry_type IN ('charge', 'credit', 'debit', 'reversal')",
        )
        batch.drop_index("ux_ledger_entries_topup_order_id")
        batch.drop_constraint("fk_ledger_entries_topup_order", type_="foreignkey")
        batch.drop_column("topup_order_id")

    op.drop_table("payment_callbacks")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION payment_callbacks_append_only()")
    op.drop_table("mock_payment_transactions")
    op.drop_table("topup_orders")
