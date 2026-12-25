"""C: independent approvals; no implicit acquisition of the legacy account."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"


def authorize(db, down=False):
    names = sorted(set(sa.inspect(db).get_table_names()) - {"alembic_version"})
    if db.dialect.name == "postgresql":
        db.exec_driver_sql(
            "LOCK TABLE "
            + ",".join(db.dialect.identifier_preparer.quote(n) for n in names)
            + " IN ACCESS EXCLUSIVE MODE"
        )
    elif not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    if down:
        for t, msg in [
            ("admin_idempotency_records", "non-empty admin_idempotency_records"),
            ("users", "non-empty identity"),
            ("customer_policies", "cannot discard customer policies"),
        ]:
            if db.scalar(sa.select(1).select_from(sa.table(t)).limit(1)):
                raise RuntimeError(msg)
    if any(db.scalar(sa.select(1).select_from(sa.table(n)).limit(1)) for n in names):
        verify = op.get_context().config.attributes.get("verify_mt_cd")
        if down or not verify or not verify(db):
            raise RuntimeError("non-empty source requires approved MT-CD mapping")


def guard(db, table, event, check):
    name = f"cd_{table}_{event.lower()}"
    if db.dialect.name == "postgresql":
        db.exec_driver_sql(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF {check} THEN RAISE EXCEPTION 'invalid procurement' USING ERRCODE='23514';
        END IF; RETURN NEW; END $$""")
        db.exec_driver_sql(
            f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {name}()"
        )
    else:
        db.exec_driver_sql(f"""CREATE TRIGGER {name} BEFORE {event} ON {table}
            WHEN {check} BEGIN SELECT RAISE(ABORT,'invalid procurement'); END""")


def upgrade():
    db = op.get_bind()
    authorize(db)
    op.create_table(
        "purchase_permits",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("subject", sa.Uuid(), nullable=False, unique=True),
        sa.Column("alias", sa.String(64), nullable=False),
        *(
            sa.Column(n, sa.Integer(), nullable=False)
            for n in ("max_capacity", "ceiling", "capacity", "revision", "generation")
        ),
        *(
            sa.Column(n, sa.Boolean(), nullable=False)
            for n in ("permitted", "enabled", "subscribed")
        ),
        sa.CheckConstraint(
            "capacity BETWEEN 1 AND 40 AND ceiling BETWEEN 1 AND max_capacity "
            "AND max_capacity BETWEEN 1 AND 40 AND revision>0 AND generation>0",
            name="ck_purchase_limit",
        ),
    )
    op.create_table(
        "credential_refs",
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("purchase_permits.tenant_id"), primary_key=True
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("slot", sa.Uuid(), nullable=False, unique=True),
        sa.CheckConstraint("version>0", name="ck_ref_version"),
    )
    op.create_table(
        "purchase_bindings",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "version"], ["credential_refs.tenant_id", "credential_refs.version"]
        ),
    )
    guard(
        db,
        "purchase_permits",
        "INSERT",
        "NOT EXISTS (SELECT 1 FROM tenants WHERE id=NEW.tenant_id)",
    )
    guard(
        db,
        "purchase_permits",
        "UPDATE",
        """OLD.tenant_id<>NEW.tenant_id OR OLD.subject<>NEW.subject
        OR OLD.max_capacity<>NEW.max_capacity OR OLD.alias<>NEW.alias OR NEW.ceiling>OLD.ceiling
        OR NEW.revision<=OLD.revision OR NEW.generation<OLD.generation""",
    )
    guard(
        db,
        "credential_refs",
        "INSERT",
        """NOT EXISTS (SELECT 1 FROM purchase_permits
         WHERE tenant_id=NEW.tenant_id)""",
    )
    guard(db, "credential_refs", "UPDATE", "TRUE")
    if db.dialect.name == "postgresql":
        for table in ("credential_refs", "purchase_permits", "purchase_bindings"):
            guard(db, table, "DELETE", "TRUE")
    invalid = """NOT EXISTS (SELECT 1 FROM credential_refs WHERE tenant_id=NEW.tenant_id
           AND version=NEW.version)"""
    guard(db, "purchase_bindings", "INSERT", invalid)
    guard(
        db,
        "purchase_bindings",
        "UPDATE",
        invalid + " OR OLD.tenant_id<>NEW.tenant_id OR NEW.version<=OLD.version",
    )


def downgrade():
    db = op.get_bind()
    authorize(db, down=True)
    for t in ("purchase_bindings", "credential_refs", "purchase_permits"):
        op.drop_table(t)
        if db.dialect.name == "postgresql":
            for event in ("insert", "update", "delete"):
                db.exec_driver_sql(f"DROP FUNCTION cd_{t}_{event}()")
