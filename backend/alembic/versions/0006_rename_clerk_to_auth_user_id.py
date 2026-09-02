"""Rename users.clerk_user_id to auth_user_id (Clerk -> Better Auth)

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-02

"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("ix_users_clerk_user_id", table_name="users")
    op.alter_column("users", "clerk_user_id", new_column_name="auth_user_id")
    op.create_index("ix_users_auth_user_id", "users", ["auth_user_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_users_auth_user_id", table_name="users")
    op.alter_column("users", "auth_user_id", new_column_name="clerk_user_id")
    op.create_index("ix_users_clerk_user_id", "users", ["clerk_user_id"], unique=True)
