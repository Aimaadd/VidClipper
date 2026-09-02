"""Clip expiry awareness (P1-13 backend): completed clips older than the S3
retention window report expired=True with clip_url=None instead of serving a
CDN URL that points at a deleted object."""

from datetime import timedelta

import pytest

from app.models import ClipJob, ClipStatus, Video, utcnow

RETENTION_DAYS = 30  # Settings default; mirrors infra clip_retention_days


@pytest.fixture()
def video(db_session):
    video = Video(
        platform="youtube",
        source_id="dQw4w9WgXcQ",
        source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        title="Test video",
        duration_seconds=600.0,
    )
    db_session.add(video)
    db_session.commit()
    return video


def make_clip(
    db_session,
    video: Video,
    *,
    status: ClipStatus = ClipStatus.completed,
    s3_key: str | None = "clips/test.mp4",
    age_days: float = 0,
    error: str | None = None,
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        start_seconds=0,
        end_seconds=5,
        status=status,
        s3_key=s3_key,
        error=error,
        updated_at=utcnow() - timedelta(days=age_days),
    )
    db_session.add(clip)
    db_session.commit()
    return clip


def test_fresh_completed_clip_serves_url(client, db_session, video, fake_s3):
    clip = make_clip(db_session, video, age_days=1)
    for url in (f"/api/clips/share/{clip.share_slug}", f"/api/clips/{clip.id}"):
        body = client.get(url).json()
        assert body["expired"] is False
        assert body["clip_url"]


def test_expired_clip_on_share_endpoint(client, db_session, video, fake_s3):
    clip = make_clip(db_session, video, age_days=RETENTION_DAYS + 1)
    resp = client.get(f"/api/clips/share/{clip.share_slug}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["expired"] is True
    assert body["clip_url"] is None


def test_expired_clip_on_by_id_endpoint(client, db_session, video, fake_s3):
    clip = make_clip(db_session, video, age_days=RETENTION_DAYS + 1)
    resp = client.get(f"/api/clips/{clip.id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["expired"] is True
    assert body["clip_url"] is None


def test_clip_just_inside_retention_is_not_expired(client, db_session, video, fake_s3):
    clip = make_clip(db_session, video, age_days=RETENTION_DAYS - 1)
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
    assert body["clip_url"]


def test_old_failed_clip_is_not_marked_expired(client, db_session, video):
    """Expiry only applies to completed clips; an old failure stays a failure."""
    clip = make_clip(
        db_session,
        video,
        status=ClipStatus.failed,
        s3_key=None,
        error="Video unavailable",
        age_days=RETENTION_DAYS + 5,
    )
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
    assert body["status"] == "failed"


def test_old_queued_clip_is_not_marked_expired(client, db_session, video):
    clip = make_clip(
        db_session, video, status=ClipStatus.queued, s3_key=None, age_days=RETENTION_DAYS + 5
    )
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
