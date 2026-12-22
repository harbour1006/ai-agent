"""Opt-in customer ceilings. Existing customers have no implicit grant."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0009"
down_revision = "0008"


def upgrade():
    op.create_table(
        "customer_policies",
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), primary_key=True),
        sa.Column(
            "allowed_models", ARRAY(sa.Text).with_variant(sa.JSON(), "sqlite"), nullable=False
        ),
        sa.Column("self_service", sa.Boolean(), nullable=False),
        *(
            sa.Column(field, sa.Integer(), nullable=False)
            for field in ("rpm_limit", "concurrency_limit", "max_keys", "revision")
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "rpm_limit > 0 AND concurrency_limit > 0 AND max_keys > 0 AND revision > 0",
            name="ck_policy_limits",
        ),
    )


def downgrade():
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("LOCK TABLE customer_policies IN ACCESS EXCLUSIVE MODE"))
    if conn.scalar(sa.text("SELECT count(*) FROM customer_policies")):
        raise RuntimeError("cannot discard customer policies")
    op.drop_table("customer_policies")
