"""Clip thumbnails + progress phase; unique video (platform, source_id)

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-04

"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("clip_jobs", sa.Column("thumb_s3_key", sa.Text(), nullable=True))
    op.add_column("clip_jobs", sa.Column("phase", sa.String(length=16), nullable=True))
    # Pre-launch: no duplicate rows exist to clean up first.
    op.create_unique_constraint(
        "uq_video_platform_source", "videos", ["platform", "source_id"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_video_platform_source", "videos", type_="unique")
    op.drop_column("clip_jobs", "phase")
    op.drop_column("clip_jobs", "thumb_s3_key")
