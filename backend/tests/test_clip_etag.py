"""Clip poll ETag/304 support (P2-4): conditional GETs on the status poll
endpoints skip serialization (and the video join) when nothing changed."""

import pytest

from app.auth import get_current_user_optional
from app.main import app
from app.models import ClipJob, ClipStatus, User, Video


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
    user = User(auth_user_id="user_etag_owner", email="owner@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def stranger(db_session):
    user = User(auth_user_id="user_etag_stranger", email="stranger@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


def make_clip(db_session, video, *, user=None, status=ClipStatus.queued):
    clip = ClipJob(
        video_id=video.id,
        user_id=user.id if user else None,
        start_seconds=0,
        end_seconds=5,
        status=status,
    )
    db_session.add(clip)
    db_session.commit()
    return clip


class TestGetClipEtag:
    def test_first_get_returns_weak_etag(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.get(f"/api/clips/{clip.id}")
        assert resp.status_code == 200
        assert resp.headers["etag"].startswith('W/"')

    def test_matching_if_none_match_returns_empty_304(self, client, db_session, video):
        clip = make_clip(db_session, video)
        etag = client.get(f"/api/clips/{clip.id}").headers["etag"]

        resp = client.get(f"/api/clips/{clip.id}", headers={"If-None-Match": etag})
        assert resp.status_code == 304
        assert resp.content == b""
        assert resp.headers["etag"] == etag

    def test_multiple_candidates_in_if_none_match(self, client, db_session, video):
        clip = make_clip(db_session, video)
        etag = client.get(f"/api/clips/{clip.id}").headers["etag"]

        resp = client.get(
            f"/api/clips/{clip.id}",
            headers={"If-None-Match": f'W/"other", {etag}'},
        )
        assert resp.status_code == 304

    def test_state_change_gives_new_etag_and_200(self, client, db_session, video):
        clip = make_clip(db_session, video)
        old_etag = client.get(f"/api/clips/{clip.id}").headers["etag"]

        clip.status = ClipStatus.processing
        clip.phase = "downloading"
        db_session.commit()

        resp = client.get(f"/api/clips/{clip.id}", headers={"If-None-Match": old_etag})
        assert resp.status_code == 200
        assert resp.json()["status"] == "processing"
        assert resp.headers["etag"] != old_etag

    def test_stale_if_none_match_is_200(self, client, db_session, video):
        clip = make_clip(db_session, video)
        resp = client.get(
            f"/api/clips/{clip.id}", headers={"If-None-Match": 'W/"stale"'}
        )
        assert resp.status_code == 200

    def test_authz_runs_before_the_304_shortcut(
        self, client, db_session, video, owner, stranger, as_user
    ):
        clip = make_clip(db_session, video, user=owner)
        as_user(owner)
        etag = client.get(f"/api/clips/{clip.id}").headers["etag"]

        # A matching ETag must never confirm a foreign clip id via a 304.
        as_user(stranger)
        resp = client.get(f"/api/clips/{clip.id}", headers={"If-None-Match": etag})
        assert resp.status_code == 404

        as_user(None)
        resp = client.get(f"/api/clips/{clip.id}", headers={"If-None-Match": etag})
        assert resp.status_code == 404


class TestSharedClipEtag:
    def test_share_get_returns_etag_and_304_on_match(self, client, db_session, video):
        clip = make_clip(db_session, video)
        first = client.get(f"/api/clips/share/{clip.share_slug}")
        assert first.status_code == 200
        etag = first.headers["etag"]
        assert etag.startswith('W/"')

        resp = client.get(
            f"/api/clips/share/{clip.share_slug}", headers={"If-None-Match": etag}
        )
        assert resp.status_code == 304
        assert resp.content == b""

    def test_share_state_change_gives_new_etag_and_200(
        self, client, db_session, video, fake_s3
    ):
        clip = make_clip(db_session, video)
        old_etag = client.get(f"/api/clips/share/{clip.share_slug}").headers["etag"]

        clip.status = ClipStatus.completed
        clip.s3_key = "clips/x.mp4"
        db_session.commit()

        resp = client.get(
            f"/api/clips/share/{clip.share_slug}", headers={"If-None-Match": old_etag}
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "completed"
        assert resp.headers["etag"] != old_etag

    def test_unknown_slug_is_404_even_with_if_none_match(self, client):
        resp = client.get(
            "/api/clips/share/nope", headers={"If-None-Match": 'W/"anything"'}
        )
        assert resp.status_code == 404
