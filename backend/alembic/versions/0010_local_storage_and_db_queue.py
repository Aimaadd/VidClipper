"""Local app: disk storage keys and a database-backed job queue

Renames the S3 key columns to storage-neutral names and adds the queue
bookkeeping the worker now polls on instead of SQS (attempt count and
retry-backoff time) to clip_jobs and publish_jobs.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-10

"""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

_JOB_TABLES = ("clip_jobs", "publish_jobs")


def upgrade() -> None:
    op.alter_column("clip_jobs", "s3_key", new_column_name="media_key")
    op.alter_column("clip_jobs", "thumb_s3_key", new_column_name="thumb_key")
    for table in _JOB_TABLES:
        op.add_column(
            table,
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        )
        op.add_column(table, sa.Column("available_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table in _JOB_TABLES:
        op.drop_column(table, "available_at")
        op.drop_column(table, "attempts")
    op.alter_column("clip_jobs", "thumb_key", new_column_name="thumb_s3_key")
    op.alter_column("clip_jobs", "media_key", new_column_name="s3_key")
