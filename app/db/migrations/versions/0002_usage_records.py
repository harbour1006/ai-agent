"""usage_records

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_price = sa.Numeric(12, 6)
_amount = sa.Numeric(20, 8)


def upgrade() -> None:
    op.create_table(
        "usage_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("upstream_request_id", sa.String(128), nullable=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("key_id", sa.Uuid(), sa.ForeignKey("api_keys.id"), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("upstream_model_reported", sa.String(200), nullable=True),
        sa.Column("stream", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(40), nullable=False),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cached_tokens", sa.BigInteger(), nullable=False),
        sa.Column("completion_tokens", sa.BigInteger(), nullable=False),
        sa.Column("reasoning_tokens", sa.BigInteger(), nullable=True),
        sa.Column("usage_source", sa.String(16), nullable=False),
        sa.Column("price_input", _price, nullable=False),
        sa.Column("price_cached", _price, nullable=False),
        sa.Column("price_output", _price, nullable=False),
        sa.Column("amount", _amount, nullable=False),
        sa.Column("cost_input", _price, nullable=False),
        sa.Column("cost_cached", _price, nullable=False),
        sa.Column("cost_output", _price, nullable=False),
        sa.Column("cost_amount", _amount, nullable=False),
        sa.Column("needs_reconcile", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "usage_source IN ('upstream', 'estimated', 'none')",
            name="ck_usage_records_usage_source",
        ),
    )
    op.create_index("ux_usage_records_request_id", "usage_records", ["request_id"], unique=True)
    op.create_index(
        "ix_usage_records_customer_started", "usage_records", ["customer_id", "started_at"]
    )
    op.create_index(
        "ix_usage_records_upstream_request_id", "usage_records", ["upstream_request_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_usage_records_upstream_request_id", table_name="usage_records")
    op.drop_index("ix_usage_records_customer_started", table_name="usage_records")
    op.drop_index("ux_usage_records_request_id", table_name="usage_records")
    op.drop_table("usage_records")
