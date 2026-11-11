"""Clip creation: the committed `queued` row is the queue entry."""

import pytest

from app.config import get_settings
from app.models import ClipJob, ClipStatus, Video

CLIPS_URL = "/api/clips"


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


def _body(video: Video, start: float = 0, end: float = 5) -> dict:
    return {"video_id": video.id, "start_seconds": start, "end_seconds": end}


def test_create_queues_a_job(client, db_session, video):
    resp = client.post(CLIPS_URL, json=_body(video))
    assert resp.status_code == 201
    job = db_session.get(ClipJob, resp.json()["id"])
    assert job.status == ClipStatus.queued
    assert job.attempts == 0
    assert job.available_at is None


def test_unknown_video_is_404(client, db_session):
    resp = client.post(CLIPS_URL, json={"video_id": "nope", "start_seconds": 0, "end_seconds": 5})
    assert resp.status_code == 404
    assert db_session.query(ClipJob).count() == 0


@pytest.mark.parametrize(
    ("start", "end"),
    [(5, 5), (10, 2)],
)
def test_empty_or_reversed_range_is_422(client, db_session, video, start, end):
    assert client.post(CLIPS_URL, json=_body(video, start, end)).status_code == 422
    assert db_session.query(ClipJob).count() == 0


def test_clip_longer_than_the_limit_is_422(client, db_session, video):
    too_long = get_settings().max_clip_seconds + 1
    assert client.post(CLIPS_URL, json=_body(video, 0, too_long)).status_code == 422


def test_range_past_the_end_of_the_video_is_422(client, db_session, video):
    assert client.post(CLIPS_URL, json=_body(video, 598, 610)).status_code == 422


def test_infinite_bounds_rejected(client, db_session, video):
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
    assert db_session.query(ClipJob).count() == 0


def test_original_clip_with_a_title_is_stored(client, db_session, video):
    spec = {"layout": "original", "title": {"text": "  Best play  ", "position": "bottom"}}
    resp = client.post(CLIPS_URL, json={**_body(video), "render_spec": spec})
    assert resp.status_code == 201
    stored = db_session.get(ClipJob, resp.json()["id"]).render_spec
    assert stored["layout"] == "original"
    assert stored["title"] == {"text": "Best play", "position": "bottom"}


@pytest.mark.parametrize(
    "spec",
    [
        {"layout": "original"},  # nothing to render
        {"layout": "original", "title": {"text": "   "}},
        {"layout": "original", "title": {"text": "Hi"}, "captions": {"enabled": True}},
    ],
)
def test_invalid_title_specs_are_422(client, db_session, video, spec):
    resp = client.post(CLIPS_URL, json={**_body(video), "render_spec": spec})
    assert resp.status_code == 422
    assert db_session.query(ClipJob).count() == 0
