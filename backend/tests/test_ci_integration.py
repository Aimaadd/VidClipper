"""Integration tests against a real Postgres (CI and local).

Covers what the SQLite unit suite cannot: FOR UPDATE SKIP LOCKED claiming,
and one full worker pass with real ffmpeg. FAKE_MEDIA=1 makes extraction
render a local testsrc clip instead of touching the network.

Guarded by CI_INTEGRATION=1 so the normal unit suite skips this file. Needs
DATABASE_URL pointing at a migrated Postgres (alembic upgrade head) and
FAKE_MEDIA=1; ffmpeg on PATH.
"""

import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("CI_INTEGRATION") != "1",
    reason="integration-only: needs Postgres (set CI_INTEGRATION=1)",
)


@pytest.fixture()
def settings():
    from app.config import get_settings

    s = get_settings()
    assert "sqlite" not in s.database_url, "integration test needs a real Postgres"
    assert s.fake_media, "FAKE_MEDIA=1 required (extraction must not hit the network)"
    return s


def _queued_clip(db) -> str:
    from app.models import ClipJob, Platform, Video

    video = Video(
        platform=Platform.youtube,
        source_url="https://www.youtube.com/watch?v=ci-integration",
        source_id=f"ci-{uuid.uuid4().hex[:12]}",
        title="CI integration source",
        duration_seconds=60.0,
    )
    db.add(video)
    db.flush()
    clip = ClipJob(video_id=video.id, start_seconds=1.0, end_seconds=4.0)
    db.add(clip)
    db.commit()
    return clip.id


def _clear_queue(db) -> None:
    from sqlalchemy import update

    from app.models import ClipJob, ClipStatus, PublishJob

    for model in (ClipJob, PublishJob):
        db.execute(
            update(model)
            .where(model.status == ClipStatus.queued)
            .values(status=ClipStatus.failed, error="cleared by integration test")
        )
    db.commit()


def test_locked_job_is_skipped_by_another_worker(settings):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import ClipJob
    from worker.main import claim_next_job

    with SessionLocal() as db:
        _clear_queue(db)
        first = _queued_clip(db)
        second = _queued_clip(db)

    # Worker A holds a row lock on the first job (mid-claim).
    with SessionLocal() as worker_a:
        worker_a.scalar(select(ClipJob).where(ClipJob.id == first).with_for_update())
        # Worker B must skip it rather than wait or double-claim.
        assert claim_next_job() == ("clip", second)
        worker_a.rollback()


def test_worker_pass_completes_a_fake_clip(settings, media_dir):
    from app.db import SessionLocal
    from app.models import ClipJob, ClipStatus
    from worker.main import run_once

    with SessionLocal() as db:
        _clear_queue(db)
        clip_job_id = _queued_clip(db)

    assert run_once() == ("clip", clip_job_id)

    with SessionLocal() as db:
        row = db.get(ClipJob, clip_job_id)
        assert row.status == ClipStatus.completed
        assert row.media_key == f"clips/{clip_job_id}.mp4"
        assert row.completed_at is not None
        assert row.error is None
    assert (media_dir / row.media_key).stat().st_size > 0
