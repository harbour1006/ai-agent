"""Reconciliation history, append-only audit events and upstream balance snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "reconciliation_runs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("environment", sa.String, nullable=False),
        sa.Column("source_scope", sa.String, nullable=False),
        sa.Column("period_start", timestamp, nullable=False),
        sa.Column("period_end", timestamp, nullable=False),
        sa.Column("source_digest", sa.String, nullable=False),
        sa.Column("rules_version", sa.String, nullable=False),
        sa.Column("fingerprint", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("summary", sa.JSON, nullable=False),
        sa.Column("previous_run_id", sa.Uuid, sa.ForeignKey("reconciliation_runs.id")),
        sa.Column("started_at", timestamp, nullable=False),
        sa.Column("finished_at", timestamp, nullable=False),
        sa.CheckConstraint("period_start < period_end", name="ck_reconciliation_runs_period"),
    )
    op.create_index(
        "ux_reconciliation_runs_fingerprint", "reconciliation_runs", ["fingerprint"], unique=True
    )
    op.create_index(
        "ix_reconciliation_runs_period",
        "reconciliation_runs",
        ["environment", "period_start", "period_end", "started_at"],
    )
    op.create_table(
        "reconciliation_findings",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("reconciliation_runs.id"), nullable=False),
        sa.Column("finding_type", sa.String, nullable=False),
        sa.Column("severity", sa.String, nullable=False),
        sa.Column("request_id", sa.String),
        sa.Column("upstream_request_id", sa.String),
        sa.Column("customer_id", sa.Uuid),
        sa.Column("key_id", sa.Uuid),
        sa.Column("model", sa.String),
        sa.Column("details", sa.JSON, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.CheckConstraint(
            "severity IN ('error', 'review')", name="ck_reconciliation_findings_severity"
        ),
    )
    op.create_index("ix_reconciliation_findings_run_id", "reconciliation_findings", ["run_id"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("operator", sa.String, nullable=False),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("object_type", sa.String, nullable=False),
        sa.Column("object_id", sa.String, nullable=False),
        sa.Column("result", sa.String, nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
    )
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])
    op.create_index(
        "ix_audit_events_object_created", "audit_events", ["object_type", "object_id", "created_at"]
    )
    op.create_index("ix_audit_events_operator_created", "audit_events", ["operator", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            CREATE FUNCTION audit_events_append_only() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'audit_events is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        op.execute("""
            CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
            FOR EACH ROW EXECUTE FUNCTION audit_events_append_only()
        """)
    op.create_table(
        "upstream_balance_snapshots",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("account", sa.String, nullable=False),
        sa.Column("balance_micro", sa.BigInteger, nullable=False),
        sa.Column("observed_at", timestamp, nullable=False),
        sa.Column("operator", sa.String, nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
    )
    op.create_index(
        "ix_upstream_balance_snapshots_account_observed",
        "upstream_balance_snapshots",
        ["account", "observed_at"],
    )


def downgrade() -> None:
    op.drop_table("upstream_balance_snapshots")
    op.drop_table("audit_events")
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION audit_events_append_only()")
    op.drop_table("reconciliation_findings")
    op.drop_table("reconciliation_runs")
