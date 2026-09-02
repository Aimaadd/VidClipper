"""Add clip job phase timestamps for SLO measurement

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-02

"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "clip_jobs",
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "clip_jobs",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("clip_jobs", "completed_at")
    op.drop_column("clip_jobs", "processing_started_at")
