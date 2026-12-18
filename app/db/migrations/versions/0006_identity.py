"""Web users, server-side sessions and one-time invitations."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("username", sa.String, nullable=False),
        sa.Column("username_normalized", sa.String, nullable=False, unique=True),
        sa.Column("email", sa.String, nullable=False),
        sa.Column("email_normalized", sa.String, nullable=False, unique=True),
        sa.Column("display_name", sa.String, nullable=False),
        sa.Column("password_hash", sa.String),
        sa.Column("role", sa.String, nullable=False),
        sa.Column("customer_id", sa.Uuid, sa.ForeignKey("customers.id")),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("password_changed_at", timestamp),
        sa.Column("last_login_at", timestamp),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("updated_at", timestamp, nullable=False),
        sa.CheckConstraint(
            "(role = 'customer' AND customer_id IS NOT NULL) OR "
            "(role IN ('super_admin','operator','finance') AND customer_id IS NULL)",
            name="ck_users_role_customer",
        ),
        sa.CheckConstraint(
            "status IN ('invited','active','disabled','reset_required')", name="ck_users_status"
        ),
        sa.CheckConstraint(
            "status = 'disabled' OR (status = 'active' AND password_hash IS NOT NULL) OR "
            "(status IN ('invited','reset_required') AND password_hash IS NULL)",
            name="ck_users_password",
        ),
    )
    op.create_index("ix_users_customer_id", "users", ["customer_id"])
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token_hash", sa.String, nullable=False, unique=True),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("last_active_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("revoked_at", timestamp),
        sa.Column("revoke_reason", sa.String),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])
    op.create_table(
        "user_invitations",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("purpose", sa.String, nullable=False),
        sa.Column("token_hash", sa.String, nullable=False, unique=True),
        sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("used_at", timestamp),
        sa.Column("revoked_at", timestamp),
        sa.CheckConstraint("purpose IN ('activate','reset')", name="ck_user_invitations_purpose"),
    )
    op.create_index("ix_user_invitations_user_id", "user_invitations", ["user_id"])
    pending = sa.text("used_at IS NULL AND revoked_at IS NULL")
    op.create_index(
        "ux_user_invitations_pending",
        "user_invitations",
        ["user_id", "purpose"],
        unique=True,
        postgresql_where=pending,
        sqlite_where=pending,
    )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text("LOCK TABLE users, user_sessions, user_invitations IN ACCESS EXCLUSIVE MODE")
        )
    for name in ("user_invitations", "user_sessions", "users"):
        table = sa.table(name)
        if conn.scalar(sa.select(sa.literal(1)).select_from(table).limit(1)):
            raise RuntimeError(
                "refusing to drop non-empty identity tables; archive and clear first"
            )
    op.drop_table("user_invitations")
    op.drop_table("user_sessions")
    op.drop_table("users")
