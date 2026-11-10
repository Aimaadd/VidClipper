"""Clip expiry: with a retention window set, completed clips older than it
report expired=True and no URLs (the worker sweep deletes their files).
The default (0 days) keeps clips forever."""

from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import ClipJob, ClipStatus, Video, utcnow

RETENTION_DAYS = 30


@pytest.fixture()
def retention(monkeypatch):
    monkeypatch.setattr(get_settings(), "clip_retention_days", RETENTION_DAYS)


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
    media_key: str | None = "clips/test.mp4",
    age_days: float = 0,
    error: str | None = None,
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        start_seconds=0,
        end_seconds=5,
        status=status,
        media_key=media_key,
        error=error,
        updated_at=utcnow() - timedelta(days=age_days),
    )
    db_session.add(clip)
    db_session.commit()
    return clip


def test_clips_never_expire_by_default(client, db_session, video):
    clip = make_clip(db_session, video, age_days=3650)
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
    assert body["clip_url"] == "http://localhost:8000/media/clips/test.mp4"
    assert body["download_url"] == "http://localhost:8000/media/clips/test.mp4?download=1"


def test_fresh_completed_clip_serves_url(client, db_session, video, retention):
    clip = make_clip(db_session, video, age_days=1)
    for url in (f"/api/clips/share/{clip.share_slug}", f"/api/clips/{clip.id}"):
        body = client.get(url).json()
        assert body["expired"] is False
        assert body["clip_url"]


@pytest.mark.parametrize("path", ["/api/clips/share/{slug}", "/api/clips/{id}"])
def test_expired_clip_has_no_urls(client, db_session, video, retention, path):
    clip = make_clip(db_session, video, age_days=RETENTION_DAYS + 1)
    resp = client.get(path.format(slug=clip.share_slug, id=clip.id))
    assert resp.status_code == 200
    body = resp.json()
    assert body["expired"] is True
    assert body["clip_url"] is None
    assert body["download_url"] is None


def test_clip_just_inside_retention_is_not_expired(client, db_session, video, retention):
    clip = make_clip(db_session, video, age_days=RETENTION_DAYS - 1)
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
    assert body["clip_url"]


def test_old_failed_clip_is_not_marked_expired(client, db_session, video, retention):
    """Expiry only applies to completed clips; an old failure stays a failure."""
    clip = make_clip(
        db_session,
        video,
        status=ClipStatus.failed,
        media_key=None,
        error="Video unavailable",
        age_days=RETENTION_DAYS + 5,
    )
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
    assert body["status"] == "failed"


def test_old_queued_clip_is_not_marked_expired(client, db_session, video, retention):
    clip = make_clip(
        db_session, video, status=ClipStatus.queued, media_key=None, age_days=RETENTION_DAYS + 5
    )
    body = client.get(f"/api/clips/{clip.id}").json()
    assert body["expired"] is False
