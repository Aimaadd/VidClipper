"""Clip creation with a vertical render_spec: storage, round-trip, rejection."""

import pytest
from sqlalchemy import select

from app.auth import get_current_user_optional
from app.main import app
from app.models import ClipJob, User, Video
from app.ratelimit import reset_all_limiters

CLIPS_URL = "/api/clips"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


@pytest.fixture(autouse=True)
def authed(db_session):
    # Clip creation requires sign-in; authenticate every request in this module.
    user = User(auth_user_id="render_req_user", email="render@example.com")
    db_session.add(user)
    db_session.commit()
    app.dependency_overrides[get_current_user_optional] = lambda: user
    yield user
    app.dependency_overrides.pop(get_current_user_optional, None)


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


REGION_FULL = {"x": 0, "y": 0, "w": 1, "h": 1}
REGION_TOP = {"x": 0.1, "y": 0.05, "w": 0.3, "h": 0.25}

VALID_SPECS = {
    "split": {
        "layout": "split",
        "regions": {"screen": REGION_FULL, "camera": REGION_TOP},
        "captions": {"enabled": True, "preset": "bold_center"},
    },
    "pip": {
        "layout": "pip",
        "regions": {"screen": REGION_FULL, "camera": REGION_TOP},
    },
    "fill": {
        "layout": "fill",
        "regions": {"screen": REGION_FULL},
        "captions": {"enabled": True, "preset": "karaoke_bottom"},
    },
    "crop": {
        "layout": "crop",
        "regions": {"screen": {"x": 0.2, "y": 0, "w": 0.4, "h": 1}},
    },
}


def _body(video: Video, render_spec: dict | None = None) -> dict:
    body = {"video_id": video.id, "start_seconds": 0, "end_seconds": 5}
    if render_spec is not None:
        body["render_spec"] = render_spec
    return body


class TestRenderSpecStorage:
    @pytest.mark.parametrize("layout", ["split", "pip", "fill", "crop"])
    def test_valid_spec_is_stored_and_round_trips(
        self, client, db_session, video, fake_sqs, layout
    ):
        spec = VALID_SPECS[layout]
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        assert resp.status_code == 201
        out = resp.json()
        assert out["render_spec"]["layout"] == layout
        assert set(out["render_spec"]["regions"]) == set(spec["regions"])

        clip = db_session.scalar(select(ClipJob).where(ClipJob.id == out["id"]))
        assert clip.render_spec is not None
        assert clip.render_spec["layout"] == layout
        # Persisted JSON must round-trip through the response shape exactly.
        assert out["render_spec"] == clip.render_spec
        assert len(fake_sqs.sent) == 1

    def test_region_coordinates_persist_exactly(self, client, db_session, video, fake_sqs):
        resp = client.post(CLIPS_URL, json=_body(video, VALID_SPECS["split"]))
        clip = db_session.scalar(select(ClipJob).where(ClipJob.id == resp.json()["id"]))
        assert clip.render_spec["regions"]["camera"] == {
            "x": 0.1,
            "y": 0.05,
            "w": 0.3,
            "h": 0.25,
        }
        assert clip.render_spec["captions"] == {"enabled": True, "preset": "bold_center"}

    def test_null_render_spec_stays_none(self, client, db_session, video, fake_sqs):
        resp = client.post(CLIPS_URL, json={**_body(video), "render_spec": None})
        assert resp.status_code == 201
        assert resp.json()["render_spec"] is None
        clip = db_session.scalar(select(ClipJob).where(ClipJob.id == resp.json()["id"]))
        assert clip.render_spec is None

    def test_absent_render_spec_stays_none(self, client, db_session, video, fake_sqs):
        resp = client.post(CLIPS_URL, json=_body(video))
        assert resp.status_code == 201
        assert resp.json()["render_spec"] is None


class TestRenderSpecRejection:
    def _assert_rejected_cleanly(self, resp, db_session, fake_sqs):
        assert resp.status_code == 422
        assert db_session.scalar(select(ClipJob)) is None
        assert fake_sqs.sent == []

    def test_split_missing_camera_region(self, client, db_session, video, fake_sqs):
        spec = {"layout": "split", "regions": {"screen": REGION_FULL}}
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        self._assert_rejected_cleanly(resp, db_session, fake_sqs)
        assert "camera" in str(resp.json()["detail"])

    def test_region_out_of_bounds(self, client, db_session, video, fake_sqs):
        spec = {
            "layout": "crop",
            "regions": {"screen": {"x": 0.8, "y": 0, "w": 0.5, "h": 1}},
        }
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        self._assert_rejected_cleanly(resp, db_session, fake_sqs)

    def test_bad_layout_enum(self, client, db_session, video, fake_sqs):
        spec = {"layout": "diagonal", "regions": {"screen": REGION_FULL}}
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        self._assert_rejected_cleanly(resp, db_session, fake_sqs)

    def test_zero_size_region(self, client, db_session, video, fake_sqs):
        spec = {
            "layout": "crop",
            "regions": {"screen": {"x": 0, "y": 0, "w": 0, "h": 1}},
        }
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        self._assert_rejected_cleanly(resp, db_session, fake_sqs)

    def test_bad_caption_preset(self, client, db_session, video, fake_sqs):
        spec = {
            "layout": "fill",
            "regions": {"screen": REGION_FULL},
            "captions": {"enabled": True, "preset": "comic_sans_rainbow"},
        }
        resp = client.post(CLIPS_URL, json=_body(video, spec))
        self._assert_rejected_cleanly(resp, db_session, fake_sqs)


class TestExistingValidationStillApplies:
    def test_duration_over_max_rejected_with_valid_spec(
        self, client, db_session, video, fake_sqs
    ):
        body = {
            "video_id": video.id,
            "start_seconds": 0,
            "end_seconds": 301,  # max_clip_seconds is 300
            "render_spec": VALID_SPECS["split"],
        }
        resp = client.post(CLIPS_URL, json=body)
        assert resp.status_code == 422
        assert "limited" in resp.json()["detail"]
        assert db_session.scalar(select(ClipJob)) is None
        assert fake_sqs.sent == []

    def test_range_beyond_video_end_rejected_with_valid_spec(
        self, client, db_session, video, fake_sqs
    ):
        body = {
            "video_id": video.id,
            "start_seconds": 590,
            "end_seconds": 650,  # video is 600s
            "render_spec": VALID_SPECS["crop"],
        }
        resp = client.post(CLIPS_URL, json=body)
        assert resp.status_code == 422
        assert fake_sqs.sent == []
