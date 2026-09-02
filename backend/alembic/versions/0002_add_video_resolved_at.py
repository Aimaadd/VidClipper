"""Add videos.resolved_at for the resolve metadata cache

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-02

"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("videos", sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("videos", "resolved_at")
