"""Scheduled publishing: requested post time on publish_jobs

The worker already runs queued jobs only once available_at has passed, so a
scheduled post is a publish job created with available_at = scheduled_at.
The `canceled` status needs no DDL: statuses are plain strings.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-11

"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "publish_jobs", sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_publish_jobs_scheduled_at", "publish_jobs", ["scheduled_at"])


def downgrade() -> None:
    op.drop_index("ix_publish_jobs_scheduled_at", table_name="publish_jobs")
    op.drop_column("publish_jobs", "scheduled_at")
