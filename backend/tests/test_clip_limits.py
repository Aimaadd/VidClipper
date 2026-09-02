"""Clip creation abuse controls: hourly limits + concurrent-jobs cap (P0-3)."""

import pytest

from app.auth import get_current_user_optional
from app.main import app
from app.models import ClipJob, ClipStatus, User, Video
from app.ratelimit import reset_all_limiters

CLIPS_URL = "/api/clips"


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
def user(db_session):
    user = User(clerk_user_id="user_test_123", email="test@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def authed(user):
    app.dependency_overrides[get_current_user_optional] = lambda: user
    yield user
    app.dependency_overrides.pop(get_current_user_optional, None)


def _clip_body(video: Video) -> dict:
    return {"video_id": video.id, "start_seconds": 0, "end_seconds": 5}


def _add_jobs(db_session, user: User, video: Video, statuses: list[ClipStatus]) -> None:
    for status in statuses:
        db_session.add(
            ClipJob(
                video_id=video.id,
                user_id=user.id,
                start_seconds=0,
                end_seconds=5,
                status=status,
            )
        )
    db_session.commit()


class TestAnonymousHourlyLimit:
    def test_eleventh_anonymous_clip_from_same_ip_is_429(self, client, video, fake_sqs):
        headers = {"X-Forwarded-For": "203.0.113.5"}
        for _ in range(10):
            resp = client.post(CLIPS_URL, json=_clip_body(video), headers=headers)
            assert resp.status_code == 201
        resp = client.post(CLIPS_URL, json=_clip_body(video), headers=headers)
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1

    def test_other_ip_unaffected(self, client, video, fake_sqs):
        for _ in range(10):
            client.post(
                CLIPS_URL, json=_clip_body(video), headers={"X-Forwarded-For": "203.0.113.5"}
            )
        resp = client.post(
            CLIPS_URL, json=_clip_body(video), headers={"X-Forwarded-For": "198.51.100.7"}
        )
        assert resp.status_code == 201


class TestConcurrentJobsCap:
    def test_fourth_active_job_is_429(self, client, db_session, video, authed, fake_sqs):
        _add_jobs(db_session, authed, video, [ClipStatus.queued] * 3)
        resp = client.post(CLIPS_URL, json=_clip_body(video))
        assert resp.status_code == 429
        assert "in progress" in resp.json()["detail"]

    def test_processing_jobs_count_toward_the_cap(self, client, db_session, video, authed, fake_sqs):
        _add_jobs(
            db_session,
            authed,
            video,
            [ClipStatus.queued, ClipStatus.processing, ClipStatus.processing],
        )
        resp = client.post(CLIPS_URL, json=_clip_body(video))
        assert resp.status_code == 429

    def test_terminal_jobs_do_not_count(self, client, db_session, video, authed, fake_sqs):
        _add_jobs(
            db_session,
            authed,
            video,
            [ClipStatus.completed, ClipStatus.failed, ClipStatus.completed],
        )
        resp = client.post(CLIPS_URL, json=_clip_body(video))
        assert resp.status_code == 201

    def test_under_cap_succeeds(self, client, db_session, video, authed, fake_sqs):
        _add_jobs(db_session, authed, video, [ClipStatus.queued, ClipStatus.processing])
        resp = client.post(CLIPS_URL, json=_clip_body(video))
        assert resp.status_code == 201
        assert len(fake_sqs.sent) == 1


class TestNonFiniteInputs:
    def test_infinite_bounds_rejected(self, client, video, fake_sqs):
        # inf - inf = NaN, which fails OPEN through the duration comparisons;
        # pydantic must reject non-finite floats outright (allow_inf_nan=False).
        # Sent as a raw body: Python's json parser accepts the non-standard
        # "Infinity" token, which is how a client smuggles inf past JSON.
        resp = client.post(
            CLIPS_URL,
            content=(
                '{"video_id": "%s", "start_seconds": Infinity, "end_seconds": Infinity}'
                % video.id
            ),
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422
        assert fake_sqs.sent == []
