"""Durable deduplication of web customer creation and API key issuance."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_idempotency_records",
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("action", sa.String(32), primary_key=True),
        sa.Column("idempotency_digest", sa.String(64), primary_key=True),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("LOCK TABLE admin_idempotency_records IN ACCESS EXCLUSIVE MODE"))
    table = sa.table("admin_idempotency_records")
    if conn.scalar(sa.select(sa.literal(1)).select_from(table).limit(1)):
        raise RuntimeError(
            "refusing to drop non-empty admin_idempotency_records; archive and clear first"
        )
    op.drop_table(table.name)
