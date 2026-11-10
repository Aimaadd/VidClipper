"""Share endpoint privacy (P1-6b) and by-id / batch clip reads."""

from datetime import datetime, timezone

import pytest

from app.models import ClipJob, ClipStatus, Video

SANITIZED_ERROR = "Video is private"
GENERIC_SHARE_ERROR = "This clip could not be created"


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
    status: ClipStatus = ClipStatus.queued,
    error: str | None = None,
    media_key: str | None = None,
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        start_seconds=0,
        end_seconds=5,
        status=status,
        error=error,
        media_key=media_key,
    )
    db_session.add(clip)
    db_session.commit()
    return clip


class TestShareErrorPrivacy:
    def test_share_genericizes_failure_detail(self, client, db_session, video):
        clip = make_clip(
            db_session, video, status=ClipStatus.failed, error=SANITIZED_ERROR
        )
        resp = client.get(f"/api/clips/share/{clip.share_slug}")
        assert resp.status_code == 200
        assert resp.json()["error"] == GENERIC_SHARE_ERROR
        assert "private" not in resp.text.lower()

    def test_share_error_stays_null_for_healthy_clips(
        self, client, db_session, video
    ):
        clip = make_clip(
            db_session, video, status=ClipStatus.completed, media_key="clips/x.mp4"
        )
        resp = client.get(f"/api/clips/share/{clip.share_slug}")
        assert resp.status_code == 200
        assert resp.json()["error"] is None

    def test_by_id_keeps_sanitized_error(self, client, db_session, video):
        clip = make_clip(
            db_session, video, status=ClipStatus.failed, error=SANITIZED_ERROR
        )
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.json()["error"] == SANITIZED_ERROR


class TestBatchRead:
    def test_returns_known_ids_newest_first(self, client, db_session, video):
        first = make_clip(db_session, video)
        second = make_clip(db_session, video)
        first.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        second.created_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        db_session.commit()
        resp = client.get(f"/api/clips?ids={first.id},unknown-id,{second.id}")
        assert resp.status_code == 200
        assert [c["id"] for c in resp.json()] == [second.id, first.id]

    def test_duplicate_ids_are_collapsed(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.get(f"/api/clips?ids={clip.id},{clip.id}")
        assert [c["id"] for c in resp.json()] == [clip.id]

    def test_too_many_ids_is_422(self, client):
        ids = ",".join(f"id{i}" for i in range(101))
        assert client.get(f"/api/clips?ids={ids}").status_code == 422

    def test_ids_param_is_required(self, client):
        assert client.get("/api/clips").status_code == 422
