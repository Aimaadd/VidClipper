"""Publish endpoints: job creation, validation, limits and listing."""

from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import ClipJob, ClipStatus, PublishJob, PublishTarget, Video, utcnow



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
    completed_at=None,
    media_key: str | None = "clips/x.mp4",
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        start_seconds=0,
        end_seconds=5,
        status=status,
        media_key=media_key,
        completed_at=completed_at
        or (utcnow() if status == ClipStatus.completed else None),
    )
    db_session.add(clip)
    db_session.commit()
    return clip


def publish_url(clip_id: str) -> str:
    return f"/api/clips/{clip_id}/publish"


def body(*targets: str) -> dict:
    return {"targets": [{"target": t} for t in targets]}


class TestPublishClipState:
    def test_missing_clip_is_404(self, client):
        resp = client.post(publish_url("no-such-clip"), json=body("youtube"))
        assert resp.status_code == 404

    @pytest.mark.parametrize(
        "status", [ClipStatus.queued, ClipStatus.processing, ClipStatus.failed]
    )
    def test_non_completed_clip_is_409(self, client, db_session, video, status):
        clip = make_clip(db_session, video, status=status, media_key=None)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 409

    def test_expired_clip_is_409(self, client, db_session, video, monkeypatch):
        monkeypatch.setattr(get_settings(), "clip_retention_days", 30)
        clip = make_clip(db_session, video, completed_at=utcnow() - timedelta(days=31))
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 409


class TestPublishHappyPath:
    def test_creates_one_job_and_message_per_target(
        self, client, db_session, video
    ):
        clip = make_clip(db_session, video)
        resp = client.post(publish_url(clip.id), json=body("youtube", "tiktok", "x"))
        assert resp.status_code == 201

        jobs = resp.json()
        assert [j["target"] for j in jobs] == ["youtube", "tiktok", "x"]
        assert all(j["status"] == "queued" for j in jobs)
        assert all(j["external_url"] is None and j["error"] is None for j in jobs)

        rows = db_session.query(PublishJob).filter_by(clip_id=clip.id).all()
        assert {r.id for r in rows} == {j["id"] for j in jobs}

        # Each queued row is a queue entry for the worker.
        assert all(r.status == ClipStatus.queued and r.attempts == 0 for r in rows)

    def test_default_privacy_applied_per_target(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.post(publish_url(clip.id), json=body("youtube", "tiktok"))
        assert resp.status_code == 201
        privacy = {
            r.target: r.privacy
            for r in db_session.query(PublishJob).filter_by(clip_id=clip.id)
        }
        assert privacy[PublishTarget.youtube] == "private"
        assert privacy[PublishTarget.tiktok] == "SELF_ONLY"

    def test_title_caption_and_privacy_are_stored(
        self, client, db_session, video
    ):
        clip = make_clip(db_session, video)
        resp = client.post(
            publish_url(clip.id),
            json={
                "targets": [
                    {
                        "target": "youtube",
                        "title": "My clip",
                        "caption": "look at this",
                        "privacy": "unlisted",
                    }
                ]
            },
        )
        assert resp.status_code == 201
        row = db_session.query(PublishJob).filter_by(clip_id=clip.id).one()
        assert (row.title, row.caption, row.privacy) == (
            "My clip",
            "look at this",
            "unlisted",
        )


class TestPublishValidation:
    def test_duplicate_targets_is_422(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.post(publish_url(clip.id), json=body("youtube", "youtube"))
        assert resp.status_code == 422
        assert db_session.query(PublishJob).count() == 0

    def test_empty_targets_is_422(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.post(publish_url(clip.id), json={"targets": []})
        assert resp.status_code == 422

    def test_unknown_target_is_422(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.post(publish_url(clip.id), json=body("myspace"))
        assert resp.status_code == 422


class TestListPublishes:
    def test_lists_the_clips_jobs(self, client, db_session, video):
        clip = make_clip(db_session, video)
        created = client.post(publish_url(clip.id), json=body("youtube", "x")).json()
        resp = client.get(f"/api/clips/{clip.id}/publishes")
        assert resp.status_code == 200
        assert {j["id"] for j in resp.json()} == {j["id"] for j in created}

    def test_missing_clip_is_404(self, client):
        assert client.get("/api/clips/no-such-clip/publishes").status_code == 404
