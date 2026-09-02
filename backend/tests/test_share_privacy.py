"""Share endpoint privacy (P1-6b) and owner-only clip reads (P2-1)."""

import pytest

from app.auth import get_current_user_optional
from app.main import app
from app.models import ClipJob, ClipStatus, User, Video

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


@pytest.fixture()
def owner(db_session):
    user = User(clerk_user_id="user_owner", email="owner@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def stranger(db_session):
    user = User(clerk_user_id="user_stranger", email="stranger@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    """Authenticate subsequent requests as the given user."""

    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


def make_clip(
    db_session,
    video: Video,
    *,
    user: User | None = None,
    status: ClipStatus = ClipStatus.queued,
    error: str | None = None,
    s3_key: str | None = None,
) -> ClipJob:
    clip = ClipJob(
        video_id=video.id,
        user_id=user.id if user else None,
        start_seconds=0,
        end_seconds=5,
        status=status,
        error=error,
        s3_key=s3_key,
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
        self, client, db_session, video, fake_s3
    ):
        clip = make_clip(
            db_session, video, status=ClipStatus.completed, s3_key="clips/x.mp4"
        )
        resp = client.get(f"/api/clips/share/{clip.share_slug}")
        assert resp.status_code == 200
        assert resp.json()["error"] is None

    def test_by_id_keeps_sanitized_error_for_anonymous_clip(
        self, client, db_session, video
    ):
        clip = make_clip(
            db_session, video, status=ClipStatus.failed, error=SANITIZED_ERROR
        )
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.json()["error"] == SANITIZED_ERROR

    def test_by_id_keeps_sanitized_error_for_the_owner(
        self, client, db_session, video, owner, as_user
    ):
        clip = make_clip(
            db_session, video, user=owner, status=ClipStatus.failed, error=SANITIZED_ERROR
        )
        as_user(owner)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.json()["error"] == SANITIZED_ERROR


class TestOwnerOnlyReads:
    def test_anonymous_clip_is_publicly_pollable(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == clip.id

    def test_owned_clip_404s_for_anonymous_requests(
        self, client, db_session, video, owner
    ):
        clip = make_clip(db_session, video, user=owner)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 404

    def test_owned_clip_404s_for_a_different_user(
        self, client, db_session, video, owner, stranger, as_user
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(stranger)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 404

    def test_owned_clip_200s_for_the_owner(
        self, client, db_session, video, owner, as_user
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == clip.id

    def test_share_slug_stays_public_for_owned_clips(
        self, client, db_session, video, owner, fake_s3
    ):
        clip = make_clip(
            db_session, video, user=owner, status=ClipStatus.completed, s3_key="clips/x.mp4"
        )
        resp = client.get(f"/api/clips/share/{clip.share_slug}")
        assert resp.status_code == 200
        assert resp.json()["id"] == clip.id
