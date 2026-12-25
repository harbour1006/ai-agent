"""MT-B: freeze enterprise ownership. No business data is assigned by default."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
GRANTS = ("api_keys", "customer_policies")
LEGACY = ("balance_holds", "ledger_entries", "usage_records", "topup_orders", "customer_balances")
OLD = """NOT EXISTS (SELECT 1 FROM tenants WHERE id=NEW.tenant_id
    AND self_operated AND legacy_verified AND status='active')"""
READY = """NOT EXISTS (SELECT 1 FROM tenants t WHERE t.id=NEW.tenant_id
 AND t.onboarded AND t.status='active' AND ((t.self_operated AND t.legacy_verified)
 OR (NOT t.self_operated AND EXISTS (SELECT 1 FROM users u WHERE u.id=t.first_admin_id
 AND u.role='super_admin' AND u.tenant_id=t.id))))"""


def lock(db):
    names = sorted(set(sa.inspect(db).get_table_names()) - {"alembic_version"})
    if db.dialect.name == "postgresql":
        db.exec_driver_sql(
            "LOCK TABLE "
            + ",".join(db.dialect.identifier_preparer.quote(n) for n in names)
            + " IN ACCESS EXCLUSIVE MODE"
        )
    elif not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    return names


def guard(db, table, event, condition, *, name=None):
    label = name or f"mtb_{event.lower()}_{table}"
    if db.dialect.name == "postgresql":
        db.exec_driver_sql(f"""
        CREATE OR REPLACE FUNCTION {label}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF {condition} THEN RAISE EXCEPTION 'invalid enterprise scope' USING ERRCODE='23514';
        END IF; RETURN NEW; END $$""")
        if not name:
            db.exec_driver_sql(
                f"CREATE TRIGGER {label} BEFORE {event} ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION {label}()"
            )
    else:
        if name:
            db.exec_driver_sql(f"DROP TRIGGER {label}")
        db.exec_driver_sql(f"""CREATE TRIGGER {label} BEFORE {event} ON {table}
            WHEN {condition} BEGIN SELECT RAISE(ABORT,'invalid enterprise scope'); END""")


def upgrade():
    db = op.get_bind()
    names = lock(db)
    if any(
        db.exec_driver_sql(
            f"SELECT 1 FROM {db.dialect.identifier_preparer.quote(n)} LIMIT 1"
        ).first()
        for n in names
    ):
        verify = op.get_context().config.attributes.get("verify_mt_b")
        if not verify or not verify(db):
            raise RuntimeError("non-empty source requires approved MT-B mapping")
    if db.exec_driver_sql("""SELECT 1 FROM customers c LEFT JOIN tenants t ON t.id=c.tenant_id
            WHERE t.id IS NULL OR NOT t.self_operated OR NOT t.legacy_verified OR NOT t.onboarded
            LIMIT 1""").first():
        raise RuntimeError("unverified enterprise anchor")
    for table in GRANTS:
        op.add_column(table, sa.Column("tenant_id", sa.Uuid()))
        db.exec_driver_sql(
            f"UPDATE {table} SET tenant_id=(SELECT tenant_id FROM customers "
            f"WHERE id={table}.customer_id)"
        )
        with op.batch_alter_table(table) as batch:
            batch.alter_column("tenant_id", existing_type=sa.Uuid(), nullable=False)
            batch.create_foreign_key(
                f"fk_{table}_owner", "customers", ["tenant_id", "customer_id"], ["tenant_id", "id"]
            )
            batch.create_index(f"ix_{table}_owner", ["tenant_id", "customer_id"])
        guard(
            db,
            table,
            "INSERT",
            "NOT EXISTS (SELECT 1 FROM customers WHERE id=NEW.customer_id "
            "AND tenant_id=NEW.tenant_id)",
        )
        guard(
            db, table, "UPDATE", "OLD.tenant_id<>NEW.tenant_id OR OLD.customer_id<>NEW.customer_id"
        )
    # Business tables remain single-owner. An external enterprise can ONLY have a zero account.
    for table in LEGACY:
        condition = """NOT EXISTS (SELECT 1 FROM customers c JOIN tenants t ON c.tenant_id=t.id
            WHERE c.id=NEW.customer_id AND t.legacy_verified AND t.self_operated)"""
        if table == "customer_balances":
            condition = f"({condition} AND (NEW.balance_micro<>0 OR NEW.reserved_micro<>0)) OR "
            condition += "NOT EXISTS (SELECT 1 FROM customers WHERE id=NEW.customer_id)"
        if table in ("usage_records", "topup_orders"):
            condition += " OR (NEW.key_id IS NOT NULL AND NOT EXISTS "
            condition += (
                "(SELECT 1 FROM api_keys WHERE id=NEW.key_id AND customer_id=NEW.customer_id))"
            )
        guard(db, table, "INSERT", condition)
        if table != "ledger_entries":
            guard(db, table, "UPDATE", f"OLD.customer_id<>NEW.customer_id OR {condition}")
    guard(db, "customers", "INSERT", READY, name="mt_insert_customers")
    if db.dialect.name == "sqlite" and db.exec_driver_sql("PRAGMA foreign_key_check").first():
        raise RuntimeError("enterprise reference mismatch")


def downgrade():
    db = op.get_bind()
    names = lock(db)
    for table, message in [
        ("admin_idempotency_records", "non-empty admin_idempotency_records"),
        ("users", "non-empty identity"),
        ("customer_policies", "cannot discard customer policies"),
    ]:
        if db.exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").first():
            raise RuntimeError(message)
    if any(
        db.exec_driver_sql(
            f"SELECT 1 FROM {db.dialect.identifier_preparer.quote(n)} LIMIT 1"
        ).first()
        for n in names
    ):
        raise RuntimeError("cannot discard enterprise data")
    guard(db, "customers", "INSERT", OLD, name="mt_insert_customers")
    for table in LEGACY + GRANTS:
        for event in ("insert", "update"):
            if table == "ledger_entries" and event == "update":
                continue
            label = f"mtb_{event}_{table}"
            if db.dialect.name == "postgresql":
                db.exec_driver_sql(f"DROP TRIGGER {label} ON {table}")
                db.exec_driver_sql(f"DROP FUNCTION {label}()")
            else:
                db.exec_driver_sql(f"DROP TRIGGER {label}")
    for table in GRANTS:
        with op.batch_alter_table(table) as batch:
            batch.drop_index(f"ix_{table}_owner")
            batch.drop_constraint(f"fk_{table}_owner", type_="foreignkey")
            batch.drop_column("tenant_id")
