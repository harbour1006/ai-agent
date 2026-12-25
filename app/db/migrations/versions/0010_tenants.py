"""Identity boundary. Populated copies require an externally verified manifest."""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
OLD = """(role = 'customer' AND customer_id IS NOT NULL) OR
(role IN ('super_admin','operator','finance') AND customer_id IS NULL)"""
NEW = """(role='platform_admin' AND tenant_id IS NULL AND customer_id IS NULL) OR
(role='customer' AND tenant_id IS NOT NULL AND customer_id IS NOT NULL) OR
(role IN ('super_admin','operator','finance') AND tenant_id IS NOT NULL AND customer_id IS NULL)"""


def upgrade():
    db = op.get_bind()
    pg = db.dialect.name == "postgresql"
    names = sorted(set(sa.inspect(db).get_table_names()) - {"alembic_version"})
    if pg:
        db.exec_driver_sql(
            "LOCK TABLE "
            + ",".join(db.dialect.identifier_preparer.quote(n) for n in names)
            + " IN ACCESS EXCLUSIVE MODE"
        )
    elif not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")
    verify = op.get_context().config.attributes.get("verify_mt_copy")
    populated = any(
        db.scalar(sa.select(sa.literal(1)).select_from(sa.table(n)).limit(1)) for n in names
    )
    if populated and not verify:
        raise RuntimeError("non-empty source requires approved MT-A mapping")
    mapping = verify(db) if verify else None
    if populated and not mapping:
        raise RuntimeError("missing MT-A mapping")
    now = datetime.now(UTC)
    tenants = op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("code", sa.String(48), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("first_admin_id", sa.Uuid),
        *(
            sa.Column(c, sa.Boolean, nullable=False)
            for c in ("self_operated", "legacy_verified", "onboarded")
        ),
        *(
            sa.Column(c, sa.DateTime(timezone=True), nullable=False)
            for c in ("created_at", "updated_at")
        ),
        sa.CheckConstraint(
            "status IN ('active','disabled') AND revision > 0", name="ck_tenant_status"
        ),
        sa.CheckConstraint("NOT legacy_verified OR self_operated", name="ck_tenant_legacy"),
        sa.CheckConstraint(
            "code=lower(code) AND length(code) BETWEEN 3 AND 48", name="ck_tenant_code"
        ),
    )
    op.create_index(
        "ux_single_self",
        "tenants",
        ["self_operated"],
        unique=True,
        postgresql_where=sa.text("self_operated"),
        sqlite_where=sa.text("self_operated"),
    )
    for name in ("customers", "users"):
        op.add_column(name, sa.Column("tenant_id", sa.Uuid))
    if mapping:
        db.execute(
            tenants.insert().values(
                **mapping,
                created_at=now,
                updated_at=now,
                revision=1,
                self_operated=True,
                legacy_verified=True,
                onboarded=True,
            )
        )
        for name in ("customers", "users"):
            table = sa.table(name, sa.column("tenant_id", sa.Uuid))
            db.execute(table.update().values(tenant_id=mapping["id"]))
        db.execute(
            sa.text(
                "UPDATE user_sessions SET revoked_at=:now,revoke_reason='mt_cutover' "
                "WHERE revoked_at IS NULL"
            ).bindparams(sa.bindparam("now", type_=sa.DateTime(timezone=True))),
            {"now": now},
        )
        db.execute(
            sa.text(
                "UPDATE user_invitations SET revoked_at=:now "
                "WHERE used_at IS NULL AND revoked_at IS NULL"
            ).bindparams(sa.bindparam("now", type_=sa.DateTime(timezone=True))),
            {"now": now},
        )
    with op.batch_alter_table("customers") as batch:
        batch.alter_column("tenant_id", existing_type=sa.Uuid(), nullable=False)
        batch.create_foreign_key("fk_customer_tenant", "tenants", ["tenant_id"], ["id"])
        batch.create_unique_constraint("uq_customer_owner", ["tenant_id", "id"])
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_role_customer", type_="check")
        batch.create_check_constraint("ck_users_role_customer", NEW)
        batch.create_foreign_key("fk_user_tenant", "tenants", ["tenant_id"], ["id"])
        batch.create_foreign_key(
            "fk_member_owner", "customers", ["tenant_id", "customer_id"], ["tenant_id", "id"]
        )
        batch.create_index("ix_users_tenant_id", ["tenant_id"])
    op.add_column("audit_events", sa.Column("identity_scope", sa.String(36)))
    op.add_column(
        "user_invitations",
        sa.Column("first_admin", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("user_invitations", sa.Column("code_digest", sa.String(64)))
    # No other tenant can acquire an enterprise while global 8F queries still exist.
    conditions = {
        "customers": """NOT EXISTS (SELECT 1 FROM tenants WHERE id=NEW.tenant_id
                     AND self_operated AND legacy_verified AND status='active')""",
        "users": """(NEW.tenant_id IS NOT NULL AND NOT EXISTS
                  (SELECT 1 FROM tenants WHERE id=NEW.tenant_id)) OR
                  (NEW.customer_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM customers
                  WHERE id=NEW.customer_id AND tenant_id=NEW.tenant_id))""",
        "user_invitations": """NOT EXISTS (SELECT 1 FROM users a JOIN users u ON u.id=NEW.user_id
            WHERE a.id=NEW.created_by AND ((NEW.first_admin AND NEW.purpose='activate'
            AND a.role='platform_admin' AND u.role='super_admin' AND EXISTS
            (SELECT 1 FROM tenants t WHERE t.id=u.tenant_id AND t.first_admin_id=u.id
             AND NOT t.onboarded AND t.status='active')) OR
            (NOT NEW.first_admin AND NEW.code_digest IS NULL AND
             (a.tenant_id=u.tenant_id OR (a.id=u.id AND a.role='platform_admin')))))""",
    }
    for table, condition in conditions.items():
        if pg:
            db.exec_driver_sql(f"""CREATE FUNCTION mt_insert_{table}() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN IF {condition} THEN
            RAISE EXCEPTION 'invalid identity scope' USING ERRCODE='23514';
            END IF; RETURN NEW; END $$""")
            db.exec_driver_sql(
                f"CREATE TRIGGER mt_insert BEFORE INSERT ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION mt_insert_{table}()"
            )
        else:
            db.exec_driver_sql(f"""CREATE TRIGGER mt_insert_{table} BEFORE INSERT ON {table}
                WHEN {condition} BEGIN SELECT RAISE(ABORT,'invalid identity scope'); END""")
    for table, cols in {
        "customers": ["tenant_id"],
        "users": ["tenant_id", "customer_id", "role"],
        "tenants": ["code", "self_operated", "legacy_verified"],
        "user_invitations": ["user_id", "purpose", "first_admin", "created_by", "token_hash"],
    }.items():
        if pg:
            db.exec_driver_sql(f"""CREATE FUNCTION mt_guard_{table}() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN IF {" OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in cols)} THEN
            RAISE EXCEPTION 'immutable identity'; END IF; RETURN NEW; END $$""")
            db.exec_driver_sql(
                f"CREATE TRIGGER mt_guard BEFORE UPDATE ON {table} FOR EACH ROW "
                f"EXECUTE FUNCTION mt_guard_{table}()"
            )
        else:
            db.exec_driver_sql(f"""CREATE TRIGGER mt_guard_{table} BEFORE UPDATE ON {table}
            WHEN {" OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)}
            BEGIN SELECT RAISE(ABORT,'immutable identity'); END""")


def downgrade():
    db = op.get_bind()
    for table, message in [
        ("admin_idempotency_records", "non-empty admin_idempotency_records"),
        ("users", "non-empty identity"),
        ("customer_policies", "cannot discard customer policies"),
        ("tenants", "cannot discard tenants"),
    ]:
        if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(table)).limit(1)):
            raise RuntimeError(message)
    for name in ("users", "customers", "user_invitations"):
        if db.dialect.name == "postgresql":
            db.exec_driver_sql(f"DROP TRIGGER mt_insert ON {name}")
            db.exec_driver_sql(f"DROP FUNCTION mt_insert_{name}()")
        else:
            db.exec_driver_sql(f"DROP TRIGGER mt_insert_{name}")
    for name in ("users", "customers", "tenants", "user_invitations"):
        if db.dialect.name == "postgresql":
            db.exec_driver_sql(f"DROP TRIGGER mt_guard ON {name}")
            db.exec_driver_sql(f"DROP FUNCTION mt_guard_{name}()")
        else:
            db.exec_driver_sql(f"DROP TRIGGER mt_guard_{name}")
    op.drop_column("audit_events", "identity_scope")
    op.drop_column("user_invitations", "code_digest")
    op.drop_column("user_invitations", "first_admin")
    with op.batch_alter_table("users") as batch:
        batch.drop_index("ix_users_tenant_id")
        batch.drop_constraint("fk_member_owner", type_="foreignkey")
        batch.drop_constraint("fk_user_tenant", type_="foreignkey")
        batch.drop_constraint("ck_users_role_customer", type_="check")
        batch.create_check_constraint("ck_users_role_customer", OLD)
        batch.drop_column("tenant_id")
    with op.batch_alter_table("customers") as batch:
        batch.drop_constraint("fk_customer_tenant", type_="foreignkey")
        batch.drop_constraint("uq_customer_owner", type_="unique")
        batch.drop_column("tenant_id")
    op.drop_table("tenants")
