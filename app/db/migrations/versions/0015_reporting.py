"""F: immutable account evidence. Existing unproven runs and snapshots stay sealed."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
e = import_module("app.db.migrations.versions.0014_operating")

scopes = {
    "run_scopes": ("run_id", "reconciliation_runs", "run"),
    "snapshot_scopes": ("snapshot_id", "upstream_balance_snapshots", "snapshot"),
}


def upgrade():
    db = op.get_bind()
    e.authorize(db)
    for table, (key, parent, stem) in scopes.items():
        op.create_table(
            table,
            sa.Column(key, sa.Uuid(), primary_key=True),
            e.column("tenant_id"),
            e.column("subject"),
            sa.ForeignKeyConstraint(
                ["tenant_id", "subject"], ["operating_scopes.tenant_id", "operating_scopes.subject"]
            ),
        )
        op.create_index(f"ix_{stem}_scope_owner", table, ["tenant_id", "subject"])
        e.c.guard(
            db,
            table,
            "INSERT",
            """NOT EXISTS(SELECT 1 FROM operating_scopes
            WHERE tenant_id=NEW.tenant_id AND subject=NEW.subject)""",
        )
        e.c.guard(db, table, "UPDATE", "TRUE")
        if db.dialect.name == "postgresql":
            e.c.guard(db, table, "DELETE", "TRUE")
        check = f"NOT EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.id)"
        if stem == "run":
            check += """ OR (NEW.previous_run_id IS NOT NULL AND NOT EXISTS(
              SELECT 1 FROM run_scopes x JOIN run_scopes y ON x.tenant_id=y.tenant_id
              AND x.subject=y.subject JOIN reconciliation_runs p ON y.run_id=p.id
              WHERE x.run_id=NEW.id AND y.run_id=NEW.previous_run_id
              AND p.environment=NEW.environment AND p.period_start=NEW.period_start
              AND p.period_end=NEW.period_end))"""
        e.c.guard(db, parent, "INSERT", f"EXISTS(SELECT 1 FROM operating_scopes) AND ({check})")
        e.c.guard(db, parent, "UPDATE", "EXISTS(SELECT 1 FROM operating_scopes)")
        if db.dialect.name == "postgresql":
            e.c.guard(db, parent, "DELETE", "EXISTS(SELECT 1 FROM operating_scopes)")
    e.c.guard(db, "reconciliation_findings", "UPDATE", "EXISTS(SELECT 1 FROM operating_scopes)")
    if db.dialect.name == "postgresql":
        e.c.guard(db, "reconciliation_findings", "DELETE", "EXISTS(SELECT 1 FROM operating_scopes)")
    e.c.guard(
        db,
        "reconciliation_findings",
        "INSERT",
        """EXISTS(SELECT 1 FROM operating_scopes)
        AND NOT EXISTS(SELECT 1 FROM run_scopes r WHERE r.run_id=NEW.run_id
        AND (NEW.customer_id IS NULL OR EXISTS(SELECT 1 FROM customers x
          WHERE x.id=NEW.customer_id AND x.tenant_id=r.tenant_id))
        AND (NEW.key_id IS NULL OR EXISTS(SELECT 1 FROM api_keys k WHERE k.id=NEW.key_id
          AND k.customer_id=NEW.customer_id AND k.tenant_id=r.tenant_id))
        AND (NEW.request_id IS NULL OR EXISTS(SELECT 1 FROM request_scopes q
          WHERE q.request_id=NEW.request_id AND q.tenant_id=r.tenant_id
          AND q.customer_id=NEW.customer_id)))""",
    )


def downgrade():
    db = op.get_bind()
    e.authorize(db, True)

    def drop(table, event):
        label = f"cd_{table}_{event}"
        if db.dialect.name == "postgresql":
            db.exec_driver_sql(f"DROP TRIGGER {label} ON {table}")
            db.exec_driver_sql(f"DROP FUNCTION {label}()")
        else:
            db.exec_driver_sql(f"DROP TRIGGER {label}")

    drop("reconciliation_findings", "insert")
    drop("reconciliation_findings", "update")
    if db.dialect.name == "postgresql":
        drop("reconciliation_findings", "delete")
    for table, (_, parent, _) in scopes.items():
        for event in ("insert", "update"):
            drop(parent, event)
            drop(table, event)
        if db.dialect.name == "postgresql":
            drop(table, "delete")
            drop(parent, "delete")
        op.drop_table(table)
