"""D: partition new directories away from legacy history. No test money tables."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
previous = import_module("app.db.migrations.versions.0012_procurement")


def uid(name):
    return sa.Column(name, sa.Uuid(), nullable=False)


def upgrade():
    db = op.get_bind()
    previous.authorize(db)
    op.create_table(
        "tenant_directories",
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("purchase_permits.tenant_id"), primary_key=True
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
    )
    op.create_table(
        "tenant_models",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenant_directories.tenant_id"), nullable=False
        ),
        *(
            sa.Column(n, sa.String(200), nullable=False)
            for n in ("public_id", "normalized", "name")
        ),
        sa.Column("default_max_tokens", sa.Integer(), nullable=False),
        sa.Column("published", sa.Boolean(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.UniqueConstraint("tenant_id", "id"),
        sa.UniqueConstraint("tenant_id", "normalized"),
        sa.CheckConstraint(
            "normalized=lower(public_id) AND default_max_tokens BETWEEN 1 AND 393216"
        ),
    )
    op.create_table(
        "tenant_prices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        uid("tenant_id"),
        uid("model_id"),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *(sa.Column(n, sa.Numeric(8, 2), nullable=False) for n in ("input", "cached", "output")),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("operator", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "model_id"], ["tenant_models.tenant_id", "tenant_models.id"]
        ),
        sa.UniqueConstraint("model_id", "kind", "version"),
        sa.CheckConstraint(
            "kind IN ('sale','cost') AND version>0 AND input>=cached AND cached>=0 AND output>=0 "
            "AND (kind='cost' OR (cached>0 AND output>0))"
        ),
    )
    op.create_table(
        "exercise_grants",
        sa.Column(
            "customer_id",
            sa.Uuid(),
            sa.ForeignKey("customer_policies.customer_id"),
            primary_key=True,
        ),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenant_directories.tenant_id"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]
        ),
        sa.UniqueConstraint("tenant_id", "customer_id"),
    )
    op.create_table(
        "exercise_keys",
        sa.Column("key_id", sa.Uuid(), sa.ForeignKey("api_keys.id"), primary_key=True),
        uid("tenant_id"),
        uid("customer_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["exercise_grants.tenant_id", "exercise_grants.customer_id"],
        ),
    )
    if db.dialect.name == "postgresql":
        for table in ("tenant_models", "exercise_grants", "exercise_keys"):
            previous.guard(db, table, "DELETE", "TRUE")
    for t, events in guards.items():
        for event, check in events.items():
            previous.guard(db, t, event, check)


guards = {
    "tenant_directories": {
        "INSERT": "NOT EXISTS (SELECT 1 FROM purchase_permits WHERE tenant_id=NEW.tenant_id)",
        "UPDATE": "OLD.tenant_id<>NEW.tenant_id OR NEW.revision<=OLD.revision",
    },
    "tenant_models": {
        "INSERT": "NOT EXISTS (SELECT 1 FROM tenant_directories WHERE tenant_id=NEW.tenant_id)",
        "UPDATE": "OLD.tenant_id<>NEW.tenant_id OR OLD.id<>NEW.id OR OLD.public_id<>NEW.public_id",
    },
    "tenant_prices": {
        "INSERT": """NOT EXISTS (SELECT 1 FROM tenant_models
              WHERE tenant_id=NEW.tenant_id AND id=NEW.model_id)""",
        "UPDATE": "TRUE",
        "DELETE": "TRUE",
    },
    "exercise_grants": {
        "INSERT": """NOT EXISTS (SELECT 1 FROM customer_policies
              WHERE tenant_id=NEW.tenant_id AND customer_id=NEW.customer_id
              AND revision=NEW.revision)""",
        "UPDATE": "OLD.tenant_id<>NEW.tenant_id OR OLD.customer_id<>NEW.customer_id",
    },
    "exercise_keys": {
        "INSERT": """NOT EXISTS (SELECT 1 FROM api_keys k JOIN exercise_grants g
              ON k.customer_id=g.customer_id AND k.tenant_id=g.tenant_id
              WHERE k.tenant_id=NEW.tenant_id AND k.id=NEW.key_id
              AND k.customer_id=NEW.customer_id)""",
        "UPDATE": "TRUE",
    },
}


def downgrade():
    db = op.get_bind()
    previous.authorize(db, down=True)
    for table in reversed(guards):
        op.drop_table(table)
        if db.dialect.name == "postgresql":
            if table in ("tenant_models", "exercise_grants", "exercise_keys"):
                db.exec_driver_sql(f"DROP FUNCTION cd_{table}_delete()")
            for event in guards[table]:
                db.exec_driver_sql(f"DROP FUNCTION cd_{table}_{event.lower()}()")
