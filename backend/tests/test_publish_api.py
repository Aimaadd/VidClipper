"""Publish endpoints: job creation, listing, and the Instagram connect flow."""

import json
from datetime import timedelta

import pytest

from app.auth import get_current_user_optional
from app.config import get_settings
from app.main import app
from app.models import (
    ClipJob,
    ClipStatus,
    PlatformConnection,
    PublishJob,
    PublishTarget,
    User,
    Video,
    utcnow,
)
from app.ratelimit import reset_all_limiters


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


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


@pytest.fixture()
def owner(db_session):
    user = User(clerk_user_id="user_pub_owner", email="owner@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def stranger(db_session):
    user = User(clerk_user_id="user_pub_stranger", email="stranger@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


def make_clip(
    db_session,
    video: Video,
    *,
    user: User | None = None,
    status: ClipStatus = ClipStatus.completed,
    completed_at=None,
    s3_key: str | None = "clips/x.mp4",
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        user_id=user.id if user else None,
        start_seconds=0,
        end_seconds=5,
        status=status,
        s3_key=s3_key,
        completed_at=completed_at
        or (utcnow() if status == ClipStatus.completed else None),
    )
    db_session.add(clip)
    db_session.commit()
    return clip


def seed_publish_jobs(db_session, clip: ClipJob, user: User, statuses) -> None:
    for status in statuses:
        db_session.add(
            PublishJob(
                clip_id=clip.id,
                user_id=user.id,
                target=PublishTarget.youtube,
                status=status,
            )
        )
    db_session.commit()


def publish_url(clip_id: str) -> str:
    return f"/api/clips/{clip_id}/publish"


def body(*targets: str) -> dict:
    return {"targets": [{"target": t} for t in targets]}


class TestPublishAccess:
    def test_anonymous_is_401(self, client, db_session, video, owner):
        clip = make_clip(db_session, video, user=owner)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 401

    def test_missing_clip_is_404(self, client, owner, as_user):
        as_user(owner)
        resp = client.post(publish_url("no-such-clip"), json=body("youtube"))
        assert resp.status_code == 404

    def test_other_users_clip_is_404(
        self, client, db_session, video, owner, stranger, as_user
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(stranger)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 404


class TestPublishClipState:
    @pytest.mark.parametrize(
        "status", [ClipStatus.queued, ClipStatus.processing, ClipStatus.failed]
    )
    def test_non_completed_clip_is_409(
        self, client, db_session, video, owner, as_user, status
    ):
        clip = make_clip(db_session, video, user=owner, status=status, s3_key=None)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 409

    def test_expired_clip_is_409(self, client, db_session, video, owner, as_user):
        retention = get_settings().clip_retention_days
        clip = make_clip(
            db_session,
            video,
            user=owner,
            completed_at=utcnow() - timedelta(days=retention + 1),
        )
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 409


class TestPublishHappyPath:
    def test_creates_one_job_and_message_per_target(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube", "tiktok", "x"))
        assert resp.status_code == 201

        jobs = resp.json()
        assert [j["target"] for j in jobs] == ["youtube", "tiktok", "x"]
        assert all(j["status"] == "queued" for j in jobs)
        assert all(j["external_url"] is None and j["error"] is None for j in jobs)

        rows = db_session.query(PublishJob).filter_by(clip_id=clip.id).all()
        assert {r.id for r in rows} == {j["id"] for j in jobs}

        assert len(fake_sqs.sent) == 3
        bodies = [json.loads(m["MessageBody"]) for m in fake_sqs.sent]
        assert all(b["kind"] == "publish" for b in bodies)
        assert {b["publish_job_id"] for b in bodies} == {j["id"] for j in jobs}

    def test_default_privacy_applied_per_target(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube", "tiktok"))
        assert resp.status_code == 201
        privacy = {
            r.target: r.privacy
            for r in db_session.query(PublishJob).filter_by(clip_id=clip.id)
        }
        assert privacy[PublishTarget.youtube] == "private"
        assert privacy[PublishTarget.tiktok] == "SELF_ONLY"

    def test_title_caption_and_privacy_are_stored(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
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
    def test_duplicate_targets_is_422(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube", "youtube"))
        assert resp.status_code == 422
        assert fake_sqs.sent == []

    def test_empty_targets_is_422(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json={"targets": []})
        assert resp.status_code == 422

    def test_unknown_target_is_422(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("myspace"))
        assert resp.status_code == 422


class TestPublishLimits:
    def test_active_job_cap_is_429(
        self, client, db_session, video, owner, as_user, fake_sqs, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "max_active_publish_jobs_per_user", 2)
        clip = make_clip(db_session, video, user=owner)
        seed_publish_jobs(
            db_session, clip, owner, [ClipStatus.queued, ClipStatus.processing]
        )
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 429
        assert fake_sqs.sent == []

    def test_request_spanning_the_cap_is_429(
        self, client, db_session, video, owner, as_user, fake_sqs, monkeypatch
    ):
        # 1 active + 2 requested > cap of 2: the whole request is refused.
        monkeypatch.setattr(get_settings(), "max_active_publish_jobs_per_user", 2)
        clip = make_clip(db_session, video, user=owner)
        seed_publish_jobs(db_session, clip, owner, [ClipStatus.queued])
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube", "tiktok"))
        assert resp.status_code == 429

    def test_terminal_jobs_do_not_count_toward_the_cap(
        self, client, db_session, video, owner, as_user, fake_sqs, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "max_active_publish_jobs_per_user", 2)
        clip = make_clip(db_session, video, user=owner)
        seed_publish_jobs(
            db_session, clip, owner, [ClipStatus.completed, ClipStatus.failed]
        )
        as_user(owner)
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 201

    def test_hourly_rate_limit_is_429(
        self, client, db_session, video, owner, as_user, fake_sqs, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "rate_limit_publish_per_hour", 2)
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        for _ in range(2):
            assert (
                client.post(publish_url(clip.id), json=body("youtube")).status_code
                == 201
            )
        resp = client.post(publish_url(clip.id), json=body("youtube"))
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1

    def test_rate_limit_is_per_user(
        self, client, db_session, video, owner, stranger, as_user, fake_sqs, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "rate_limit_publish_per_hour", 1)
        owner_clip = make_clip(db_session, video, user=owner)
        stranger_clip = make_clip(db_session, video, user=stranger)
        as_user(owner)
        assert (
            client.post(publish_url(owner_clip.id), json=body("youtube")).status_code
            == 201
        )
        as_user(stranger)
        resp = client.post(publish_url(stranger_clip.id), json=body("youtube"))
        assert resp.status_code == 201


class TestListPublishes:
    def test_owner_sees_their_jobs(
        self, client, db_session, video, owner, as_user, fake_sqs
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        created = client.post(publish_url(clip.id), json=body("youtube", "x")).json()
        resp = client.get(f"/api/clips/{clip.id}/publishes")
        assert resp.status_code == 200
        assert {j["id"] for j in resp.json()} == {j["id"] for j in created}

    def test_non_owner_is_404(
        self, client, db_session, video, owner, stranger, as_user
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(stranger)
        resp = client.get(f"/api/clips/{clip.id}/publishes")
        assert resp.status_code == 404

    def test_missing_clip_is_404(self, client, owner, as_user):
        as_user(owner)
        resp = client.get("/api/clips/no-such-clip/publishes")
        assert resp.status_code == 404

    def test_anonymous_is_401(self, client, db_session, video, owner):
        clip = make_clip(db_session, video, user=owner)
        resp = client.get(f"/api/clips/{clip.id}/publishes")
        assert resp.status_code == 401


class TestInstagramConnect:
    def test_unconfigured_is_503(self, client, owner, as_user, monkeypatch):
        settings = get_settings()
        monkeypatch.setattr(settings, "instagram_app_id", None)
        monkeypatch.setattr(settings, "instagram_app_secret", None)
        monkeypatch.setattr(settings, "instagram_redirect_uri", None)
        as_user(owner)
        resp = client.get("/api/connect/instagram")
        assert resp.status_code == 503

    def test_configured_redirects_to_instagram_with_state_cookie(
        self, client, owner, as_user, monkeypatch
    ):
        settings = get_settings()
        monkeypatch.setattr(settings, "instagram_app_id", "ig-app-id")
        monkeypatch.setattr(settings, "instagram_app_secret", "ig-secret")
        monkeypatch.setattr(
            settings, "instagram_redirect_uri", "https://api.example.com/api/connect/instagram/callback"
        )
        as_user(owner)
        resp = client.get("/api/connect/instagram", follow_redirects=False)
        assert resp.status_code in (302, 307)
        location = resp.headers["location"]
        assert location.startswith("https://www.instagram.com/oauth/authorize?")
        assert "client_id=ig-app-id" in location
        assert "response_type=code" in location
        set_cookie = resp.headers["set-cookie"]
        assert "ig_oauth_state=" in set_cookie
        assert "HttpOnly" in set_cookie

    def test_connect_requires_auth(self, client):
        resp = client.get("/api/connect/instagram", follow_redirects=False)
        assert resp.status_code == 401


class TestInstagramDisconnect:
    def test_delete_removes_row(self, client, db_session, owner, as_user):
        db_session.add(
            PlatformConnection(
                user_id=owner.id, platform="instagram", access_token="tok"
            )
        )
        db_session.commit()
        as_user(owner)
        resp = client.delete("/api/connections/instagram")
        assert resp.status_code == 204
        remaining = (
            db_session.query(PlatformConnection)
            .filter_by(user_id=owner.id, platform="instagram")
            .count()
        )
        assert remaining == 0

    def test_delete_is_idempotent(self, client, owner, as_user):
        as_user(owner)
        assert client.delete("/api/connections/instagram").status_code == 204
        assert client.delete("/api/connections/instagram").status_code == 204

    def test_delete_does_not_touch_other_users(
        self, client, db_session, owner, stranger, as_user
    ):
        db_session.add(
            PlatformConnection(
                user_id=stranger.id, platform="instagram", access_token="tok"
            )
        )
        db_session.commit()
        as_user(owner)
        assert client.delete("/api/connections/instagram").status_code == 204
        assert (
            db_session.query(PlatformConnection)
            .filter_by(user_id=stranger.id)
            .count()
            == 1
        )

    def test_anonymous_is_401(self, client):
        assert client.delete("/api/connections/instagram").status_code == 401
