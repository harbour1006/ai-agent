"""EF funds: keep immutable enterprise anchors; admit only explicitly enrolled owners."""

from importlib import import_module

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
b = import_module("app.db.migrations.versions.0011_enterprise")
c = import_module("app.db.migrations.versions.0012_procurement")


def column(name, typ=sa.Uuid):
    return sa.Column(name, typ, nullable=False)


def enterprise():
    return sa.ForeignKeyConstraint(
        ["tenant_id", "customer_id"], ["customers.tenant_id", "customers.id"]
    )


def owner():
    return sa.Column(
        "tenant_id", sa.Uuid, sa.ForeignKey("operating_scopes.tenant_id"), nullable=False
    )


def authorize(db, down=False):
    names = b.lock(db)
    if down:
        c.authorize(db, down=True)
    elif any(db.scalar(sa.select(1).select_from(sa.table(t)).limit(1)) for t in names):
        verify = op.get_context().config.attributes.get("verify_mt_ef")
        if not verify or not verify(db):
            raise RuntimeError("non-empty source requires approved MT-EF mapping")


checks = {
    "operating_scopes": """NOT EXISTS(SELECT 1 FROM purchase_permits WHERE tenant_id=NEW.tenant_id
    AND subject=NEW.subject)""",
    "mock_merchants": """NOT EXISTS(SELECT 1 FROM operating_scopes
        WHERE tenant_id=NEW.tenant_id)""",
    "funds_grants": """NOT EXISTS(SELECT 1 FROM customer_policies WHERE customer_id=NEW.customer_id
    AND tenant_id=NEW.tenant_id AND revision=NEW.revision)""",
    "operating_keys": """NOT EXISTS(SELECT 1 FROM api_keys k JOIN funds_grants g
    ON k.customer_id=g.customer_id AND k.tenant_id=g.tenant_id WHERE k.id=NEW.key_id
    AND g.tenant_id=NEW.tenant_id AND g.customer_id=NEW.customer_id)
    OR EXISTS(SELECT 1 FROM exercise_keys WHERE key_id=NEW.key_id)""",
    "request_scopes": """NOT EXISTS(SELECT 1 FROM api_keys k JOIN operating_scopes s
    ON k.tenant_id=s.tenant_id JOIN tenants t ON t.id=s.tenant_id WHERE k.id=NEW.key_id
    AND k.customer_id=NEW.customer_id AND s.tenant_id=NEW.tenant_id AND s.subject=NEW.subject
    AND (t.legacy_verified OR EXISTS(SELECT 1 FROM operating_keys WHERE key_id=k.id)))""",
    "request_dispatches": """NOT EXISTS(SELECT 1 FROM request_scopes s JOIN balance_holds h
        ON s.request_id=h.request_id AND s.customer_id=h.customer_id
        WHERE s.request_id=NEW.request_id AND h.status='held')""",
    "order_scopes": """NOT EXISTS(SELECT 1 FROM mock_merchants m JOIN customers x
    ON x.tenant_id=m.tenant_id
    WHERE x.id=NEW.customer_id AND m.tenant_id=NEW.tenant_id AND m.identity=NEW.merchant
    AND m.version=NEW.version)""",
}


def replace(db, restore=False):
    for table in b.LEGACY:
        owned = """SELECT 1 FROM customers x JOIN tenants t ON x.tenant_id=t.id
                   WHERE x.id=NEW.customer_id AND (t.self_operated AND t.legacy_verified"""
        if not restore:
            owned += " OR EXISTS(SELECT 1 FROM operating_scopes s WHERE s.tenant_id=t.id)"
        condition = f"NOT EXISTS({owned}))"
        if table == "customer_balances":
            condition = f"({condition} AND (NEW.balance_micro<>0 OR NEW.reserved_micro<>0)) OR "
            condition += "NOT EXISTS(SELECT 1 FROM customers WHERE id=NEW.customer_id)"
        if table in ("usage_records", "topup_orders"):
            condition += """ OR (NEW.key_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM api_keys
                WHERE id=NEW.key_id AND customer_id=NEW.customer_id))"""
        if not restore:
            enrolled = """EXISTS(SELECT 1 FROM customers x JOIN operating_scopes s
                     ON s.tenant_id=x.tenant_id WHERE x.id=NEW.customer_id)"""
            if table in ("usage_records", "balance_holds"):
                key = " AND r.key_id=NEW.key_id" if table == "usage_records" else ""
                condition += f""" OR ({enrolled} AND NOT EXISTS(SELECT 1 FROM request_scopes r
                  WHERE r.request_id=NEW.request_id AND r.customer_id=NEW.customer_id{key}))"""
            if table == "topup_orders":
                condition += f""" OR ({enrolled} AND NOT EXISTS(SELECT 1 FROM order_scopes r
                  WHERE r.order_id=NEW.id AND r.customer_id=NEW.customer_id
                  AND r.merchant=NEW.merchant AND NEW.channel='mock'))"""
            if table == "ledger_entries":
                condition += f""" OR ({enrolled} AND (
                  (NEW.entry_type='reversal' AND NEW.reverses_entry_id IS NULL)
                  OR (NEW.entry_type<>'reversal' AND NEW.reverses_entry_id IS NOT NULL)
                  OR (NEW.reverses_entry_id IS NOT NULL AND NOT EXISTS(
                    SELECT 1 FROM ledger_entries l
                    WHERE l.id=NEW.reverses_entry_id AND l.customer_id=NEW.customer_id
                    AND l.entry_type<>'reversal' AND l.amount_micro=-NEW.amount_micro))
                  OR (NEW.entry_type='charge' AND NOT EXISTS(SELECT 1 FROM request_scopes r
                    JOIN request_dispatches d ON d.request_id=r.request_id
                    WHERE r.request_id=NEW.request_id AND r.customer_id=NEW.customer_id))
                  OR (NEW.entry_type='topup' AND NOT EXISTS(SELECT 1 FROM topup_orders o
                    WHERE o.id=NEW.topup_order_id AND o.customer_id=NEW.customer_id
                    AND o.amount_micro=NEW.amount_micro))))"""
        for event in ("INSERT", "UPDATE"):
            if table == "ledger_entries" and event == "UPDATE":
                continue
            name = f"mtb_{event.lower()}_{table}"
            clause = condition
            if event == "UPDATE":
                clause = "OLD.customer_id<>NEW.customer_id OR " + clause
                if table == "topup_orders" and not restore:
                    clause = (
                        """OLD.merchant<>NEW.merchant OR OLD.amount_micro<>NEW.amount_micro
                    OR OLD.channel<>NEW.channel OR OLD.id<>NEW.id OR """
                        + clause
                    )
            b.guard(db, table, event, clause, name=name)


def upgrade():
    db = op.get_bind()
    authorize(db)
    op.create_table(
        "operating_scopes",
        sa.Column(
            "tenant_id", sa.Uuid, sa.ForeignKey("purchase_permits.tenant_id"), primary_key=True
        ),
        sa.Column("subject", sa.Uuid, unique=True, nullable=False),
        sa.UniqueConstraint("tenant_id", "subject"),
    )
    op.create_table(
        "mock_merchants",
        sa.Column(
            "tenant_id", sa.Uuid, sa.ForeignKey("operating_scopes.tenant_id"), primary_key=True
        ),
        sa.Column("identity", sa.String(128), unique=True, nullable=False),
        column("version", sa.Integer),
        sa.CheckConstraint("version>0"),
    )
    op.create_table(
        "funds_grants",
        sa.Column(
            "customer_id", sa.Uuid, sa.ForeignKey("customer_policies.customer_id"), primary_key=True
        ),
        owner(),
        column("revision", sa.Integer),
        column("epoch", sa.Integer),
        column("allow_balance", sa.Boolean),
        column("allow_topup", sa.Boolean),
        enterprise(),
        sa.UniqueConstraint("tenant_id", "customer_id"),
    )
    op.create_table(
        "operating_keys",
        sa.Column("key_id", sa.Uuid, sa.ForeignKey("api_keys.id"), primary_key=True),
        column("tenant_id"),
        column("customer_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"], ["funds_grants.tenant_id", "funds_grants.customer_id"]
        ),
    )
    op.create_table(
        "request_scopes",
        sa.Column("request_id", sa.String(64), primary_key=True),
        column("tenant_id"),
        column("subject"),
        column("customer_id"),
        sa.Column("key_id", sa.Uuid, sa.ForeignKey("api_keys.id"), nullable=False),
        column("snapshot", sa.JSON),
        enterprise(),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subject"], ["operating_scopes.tenant_id", "operating_scopes.subject"]
        ),
    )
    op.create_table(
        "order_scopes",
        sa.Column("order_id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid, sa.ForeignKey("mock_merchants.tenant_id"), nullable=False),
        column("customer_id"),
        column("merchant", sa.String(128)),
        column("version", sa.Integer),
        column("origin", sa.String(16)),
        enterprise(),
        sa.CheckConstraint("origin IN ('api','web','cli','legacy') AND version>0"),
    )
    op.create_table(
        "request_dispatches",
        sa.Column(
            "request_id",
            sa.String(64),
            sa.ForeignKey("request_scopes.request_id"),
            primary_key=True,
        ),
        column("created_at", sa.DateTime(timezone=True)),
    )
    for t, check in checks.items():
        c.guard(db, t, "INSERT", check)
        immutable = "TRUE"
        if t == "funds_grants":
            immutable = (
                check + " OR OLD.customer_id<>NEW.customer_id OR OLD.tenant_id<>NEW.tenant_id"
            )
        if t == "mock_merchants":
            immutable = """OLD.identity<>NEW.identity OR OLD.tenant_id<>NEW.tenant_id
                OR OLD.version>=NEW.version"""
        c.guard(db, t, "UPDATE", immutable)
        if db.dialect.name == "postgresql":
            c.guard(db, t, "DELETE", "TRUE")
    for table, test in {
        "mock_payment_transactions": """EXISTS(SELECT 1 FROM operating_scopes)
          AND NOT EXISTS(SELECT 1 FROM order_scopes r JOIN topup_orders o ON r.order_id=o.id
          WHERE r.order_id=NEW.order_id AND r.customer_id=NEW.customer_id
          AND r.merchant=NEW.merchant AND o.amount_micro=NEW.amount_micro
          AND o.currency=NEW.currency)""",
        "payment_callbacks": """EXISTS(SELECT 1 FROM operating_scopes) AND NEW.order_id IS NOT NULL
          AND (NOT NEW.verified OR NOT EXISTS(SELECT 1 FROM order_scopes r
          JOIN mock_payment_transactions tx ON tx.order_id=r.order_id
          WHERE r.order_id=NEW.order_id AND tx.transaction_id=NEW.transaction_id
          AND r.customer_id=tx.customer_id AND r.merchant=tx.merchant))""",
    }.items():
        c.guard(db, table, "INSERT", test)
        if table == "mock_payment_transactions":
            c.guard(
                db,
                table,
                "UPDATE",
                test
                + """ OR (EXISTS(SELECT 1 FROM operating_scopes)
            AND (OLD.transaction_id<>NEW.transaction_id OR OLD.order_id<>NEW.order_id))""",
            )
    c.guard(
        db,
        "customers",
        "INSERT",
        """EXISTS(SELECT 1 FROM operating_scopes)
        AND NOT EXISTS(SELECT 1 FROM operating_scopes WHERE tenant_id=NEW.tenant_id)""",
    )
    c.guard(
        db,
        "usage_records",
        "INSERT",
        """EXISTS(SELECT 1 FROM operating_scopes) AND
        NOT EXISTS(SELECT 1 FROM request_scopes r JOIN tenants t ON t.id=r.tenant_id
        WHERE r.request_id=NEW.request_id AND r.customer_id=NEW.customer_id
        AND r.key_id=NEW.key_id AND ((t.legacy_verified AND EXISTS(
          SELECT 1 FROM gateway_models m JOIN model_price_versions s ON s.model_id=m.id
          JOIN model_price_versions b ON b.model_id=m.id WHERE m.normalized=lower(NEW.model)
          AND s.kind='sale' AND s.id=NEW.sale_version_id AND b.kind='cost'
          AND b.id=NEW.cost_version_id AND NEW.channel_id=m.channel_id)) OR
          (NOT t.self_operated AND EXISTS(SELECT 1 FROM tenant_models m
          JOIN tenant_prices s ON s.model_id=m.id JOIN tenant_prices b ON b.model_id=m.id
          WHERE m.tenant_id=r.tenant_id AND s.tenant_id=m.tenant_id AND b.tenant_id=m.tenant_id
          AND m.normalized=lower(NEW.model) AND s.kind='sale' AND s.id=NEW.sale_version_id
          AND b.kind='cost' AND b.id=NEW.cost_version_id AND s.input=NEW.price_input
          AND s.cached=NEW.price_cached AND s.output=NEW.price_output AND b.input=NEW.cost_input
          AND b.cached=NEW.cost_cached AND b.output=NEW.cost_output))))""",
    )
    c.guard(db, "usage_records", "UPDATE", "EXISTS(SELECT 1 FROM operating_scopes)")
    replace(db)


def downgrade():
    db = op.get_bind()
    authorize(db, True)
    replace(db, True)
    for name, event in [
        ("customers", "insert"),
        ("usage_records", "insert"),
        ("usage_records", "update"),
        ("mock_payment_transactions", "insert"),
        ("mock_payment_transactions", "update"),
        ("payment_callbacks", "insert"),
    ]:
        label = f"cd_{name}_{event}"
        if db.dialect.name == "postgresql":
            db.exec_driver_sql(f"DROP TRIGGER {label} ON {name}")
            db.exec_driver_sql(f"DROP FUNCTION {label}()")
        else:
            db.exec_driver_sql(f"DROP TRIGGER {label}")
    for table in reversed(checks):
        op.drop_table(table)
        if db.dialect.name == "postgresql":
            for action in ("insert", "update", "delete"):
                db.exec_driver_sql(f"DROP FUNCTION cd_{table}_{action}()")
