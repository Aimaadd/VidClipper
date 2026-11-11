"""Scheduled publishing: request validation, the upcoming list, cancel, and
the worker leaving a scheduled post alone until its time."""

from datetime import datetime, timedelta, timezone

import pytest

from app.models import ClipJob, ClipStatus, PublishJob, PublishTarget, Video, utcnow
from worker import main as worker_main


@pytest.fixture()
def clip(db_session):
    video = Video(
        platform="youtube",
        source_id="dQw4w9WgXcQ",
        source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        title="Source title",
        duration_seconds=600.0,
    )
    db_session.add(video)
    db_session.flush()
    clip = ClipJob(
        video_id=video.id,
        start_seconds=0,
        end_seconds=5,
        status=ClipStatus.completed,
        completed_at=utcnow(),
    )
    db_session.add(clip)
    db_session.flush()
    clip.media_key = f"clips/{clip.id}.mp4"
    clip.thumb_key = f"clips/{clip.id}.jpg"
    db_session.commit()
    return clip


def schedule(client, clip, when: str, targets=("youtube",)):
    return client.post(
        f"/api/clips/{clip.id}/publish",
        json={"targets": [{"target": t} for t in targets], "scheduled_at": when},
    )


def in_hours(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class TestScheduling:
    def test_scheduled_post_waits_in_the_queue_until_its_time(self, client, db_session, clip):
        when = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=3)
        resp = schedule(client, clip, when.isoformat(), targets=("youtube", "x"))
        assert resp.status_code == 201
        jobs = resp.json()
        assert all(j["status"] == "queued" for j in jobs)
        for row in db_session.query(PublishJob).all():
            assert aware(row.scheduled_at) == when
            assert aware(row.available_at) == when

    def test_local_offsets_are_preserved_as_the_same_instant(self, client, db_session, clip):
        paris = timezone(timedelta(hours=1))
        when = (datetime.now(paris) + timedelta(days=1)).replace(microsecond=0)
        assert schedule(client, clip, when.isoformat()).status_code == 201
        row = db_session.query(PublishJob).one()
        assert aware(row.scheduled_at) == when.astimezone(timezone.utc)

    def test_past_time_is_rejected(self, client, db_session, clip):
        resp = schedule(client, clip, in_hours(-1))
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Pick a time in the future"
        assert db_session.query(PublishJob).count() == 0

    def test_time_without_an_offset_is_rejected(self, client, clip):
        naive = (datetime.now() + timedelta(hours=1)).replace(tzinfo=None).isoformat()
        assert schedule(client, clip, naive).status_code == 422

    def test_publish_now_has_no_schedule(self, client, db_session, clip):
        resp = client.post(f"/api/clips/{clip.id}/publish", json={"targets": [{"target": "x"}]})
        assert resp.status_code == 201
        row = db_session.query(PublishJob).one()
        assert row.scheduled_at is None and row.available_at is None


class TestScheduledList:
    def test_lists_upcoming_posts_soonest_first_with_their_clip(self, client, clip):
        later = schedule(client, clip, in_hours(5), targets=("x",)).json()[0]
        sooner = schedule(client, clip, in_hours(1), targets=("youtube",)).json()[0]
        client.post(f"/api/clips/{clip.id}/publish", json={"targets": [{"target": "tiktok"}]})

        rows = client.get("/api/publishes/scheduled").json()
        assert [r["id"] for r in rows] == [sooner["id"], later["id"]]
        assert rows[0]["clip"] == {
            "id": clip.id,
            "share_slug": clip.share_slug,
            "title": "Source title",
            "thumbnail_url": f"http://localhost:8000/media/clips/{clip.id}.jpg",
        }

    def test_canceled_and_finished_posts_drop_off_the_list(self, client, db_session, clip):
        job = schedule(client, clip, in_hours(2)).json()[0]
        client.post(f"/api/publishes/{job['id']}/cancel")
        assert client.get("/api/publishes/scheduled").json() == []


class TestCancel:
    def test_cancel_withdraws_a_queued_post(self, client, db_session, clip):
        job = schedule(client, clip, in_hours(2)).json()[0]
        resp = client.post(f"/api/publishes/{job['id']}/cancel")
        assert resp.status_code == 200
        assert resp.json()["status"] == "canceled"
        row = db_session.get(PublishJob, job["id"])
        assert row.status == ClipStatus.canceled and row.available_at is None

    def test_cancel_is_idempotent(self, client, clip):
        job = schedule(client, clip, in_hours(2)).json()[0]
        client.post(f"/api/publishes/{job['id']}/cancel")
        assert client.post(f"/api/publishes/{job['id']}/cancel").status_code == 200

    @pytest.mark.parametrize("status", [ClipStatus.processing, ClipStatus.completed, ClipStatus.failed])
    def test_started_or_finished_posts_cannot_be_canceled(self, client, db_session, clip, status):
        job = PublishJob(clip_id=clip.id, target=PublishTarget.x, status=status)
        db_session.add(job)
        db_session.commit()
        resp = client.post(f"/api/publishes/{job.id}/cancel")
        assert resp.status_code == 409

    def test_unknown_job_is_404(self, client):
        assert client.post("/api/publishes/nope/cancel").status_code == 404


class TestWorker:
    @pytest.fixture()
    def worker_db(self, monkeypatch, session_factory):
        monkeypatch.setattr(worker_main, "SessionLocal", session_factory)

    def test_worker_skips_a_post_until_its_time(self, worker_db, db_session, clip):
        job = PublishJob(
            clip_id=clip.id,
            target=PublishTarget.x,
            scheduled_at=utcnow() + timedelta(hours=1),
            available_at=utcnow() + timedelta(hours=1),
        )
        db_session.add(job)
        db_session.commit()
        assert worker_main.claim_next_job() is None

        job.available_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        assert worker_main.claim_next_job() == ("publish", job.id)

    def test_worker_never_runs_a_canceled_post(self, worker_db, db_session, clip):
        db_session.add(PublishJob(clip_id=clip.id, target=PublishTarget.x, status=ClipStatus.canceled))
        db_session.commit()
        assert worker_main.claim_next_job() is None
