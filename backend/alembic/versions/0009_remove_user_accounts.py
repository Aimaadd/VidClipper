"""Remove user accounts: single-owner instance

Drops the users table, every user_id column, and Better Auth's tables.
platform_connections becomes the instance-wide token store (one row per
platform) and gains refresh_token + scope, which used to live in Better
Auth's account table. Existing connections are discarded: they were keyed
to users, so the owner reconnects once.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-05

"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_BETTER_AUTH_TABLES = ("jwks", "verification", "session", "account", "user")


def upgrade() -> None:
    op.drop_index("ix_clip_jobs_user_id", table_name="clip_jobs")
    op.drop_column("clip_jobs", "user_id")

    op.drop_index("ix_publish_jobs_user_id", table_name="publish_jobs")
    op.drop_column("publish_jobs", "user_id")

    op.execute("DELETE FROM platform_connections")
    op.drop_constraint(
        "uq_connection_user_platform", "platform_connections", type_="unique"
    )
    op.drop_index("ix_platform_connections_user_id", table_name="platform_connections")
    op.drop_column("platform_connections", "user_id")
    op.add_column("platform_connections", sa.Column("refresh_token", sa.Text(), nullable=True))
    op.add_column("platform_connections", sa.Column("scope", sa.Text(), nullable=True))
    op.create_unique_constraint(
        "uq_connection_platform", "platform_connections", ["platform"]
    )

    op.drop_table("users")
    for table in _BETTER_AUTH_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')


def downgrade() -> None:
    # Restores the pre-0009 shape (empty users, nullable user_id columns).
    # Better Auth's tables are not recreated; re-run 0007's DDL if needed.
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("auth_user_id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_auth_user_id", "users", ["auth_user_id"], unique=True)

    op.drop_constraint("uq_connection_platform", "platform_connections", type_="unique")
    op.drop_column("platform_connections", "scope")
    op.drop_column("platform_connections", "refresh_token")
    op.add_column(
        "platform_connections",
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id"), nullable=True),
    )
    op.create_index(
        "ix_platform_connections_user_id", "platform_connections", ["user_id"]
    )
    op.create_unique_constraint(
        "uq_connection_user_platform", "platform_connections", ["user_id", "platform"]
    )

    op.add_column(
        "publish_jobs",
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id"), nullable=True),
    )
    op.create_index("ix_publish_jobs_user_id", "publish_jobs", ["user_id"])

    op.add_column(
        "clip_jobs",
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id"), nullable=True),
    )
    op.create_index("ix_clip_jobs_user_id", "clip_jobs", ["user_id"])
