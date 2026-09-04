"""FAKE_MEDIA resolve seam: deterministic metadata with no subprocess, and
locally generated (lavfi testsrc2) preview frames with no yt-dlp."""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import app.ytdlp as ytdlp
from app.config import get_settings
from app.models import Video
from app.ratelimit import reset_all_limiters

WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
JPEG_BYTES = b"\xff\xd8\xff\xe0fake-jpeg-payload"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


@pytest.fixture()
def fake_media(monkeypatch):
    monkeypatch.setattr(get_settings(), "fake_media", True)


@pytest.fixture()
def no_subprocess(monkeypatch):
    """Any subprocess spawn in app.ytdlp fails the test."""

    def boom(*args, **kwargs):
        raise AssertionError("fake media mode must not spawn subprocesses")

    monkeypatch.setattr(ytdlp.subprocess, "run", boom)


class TestFakeResolve:
    def test_resolve_creates_row_without_subprocess(
        self, client, db_session, fake_media, no_subprocess
    ):
        resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
        assert resp.status_code == 200
        body = resp.json()
        assert body["title"] == "Fake Video dQw4w9WgXcQ"
        assert body["duration_seconds"] == 300
        assert body["channel"] == "Fake Channel"
        assert body["thumbnail_url"] is None

        row = db_session.scalar(select(Video))
        assert row.source_id == "dQw4w9WgXcQ"
        assert row.duration_seconds == 300

    def test_fetch_metadata_is_deterministic(self, fake_media, no_subprocess):
        first = ytdlp.fetch_metadata(WATCH_URL)
        second = ytdlp.fetch_metadata(WATCH_URL)
        assert first == second
        assert first == {
            "id": "dQw4w9WgXcQ",
            "title": "Fake Video dQw4w9WgXcQ",
            "duration": 300,
            "channel": "Fake Channel",
            "thumbnail": None,
        }

    def test_real_mode_still_spawns_yt_dlp(self, monkeypatch):
        # Guard against the seam leaking into normal operation.
        assert get_settings().fake_media is False
        seen: list[list[str]] = []

        def fake_run(cmd, capture_output, text, timeout):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
        ytdlp.fetch_metadata(WATCH_URL)
        assert len(seen) == 1
        assert seen[0][0] == "yt-dlp"


class TestFakeFrame:
    @pytest.fixture()
    def video(self, db_session):
        video = Video(
            platform="youtube",
            source_id="dQw4w9WgXcQ",
            source_url=WATCH_URL,
            title="Test video",
            duration_seconds=600.0,
        )
        db_session.add(video)
        db_session.commit()
        return video

    def test_frame_runs_local_lavfi_ffmpeg_only(
        self, client, video, fake_media, monkeypatch
    ):
        seen: list[list[str]] = []

        def fake_run(cmd, capture_output, text, timeout):
            seen.append(cmd)
            assert cmd[0] == "ffmpeg", "fake mode must never spawn yt-dlp"
            Path(cmd[-1]).write_bytes(JPEG_BYTES)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
        resp = client.get(f"/api/videos/{video.id}/frame?t=12.5")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.content == JPEG_BYTES

        assert len(seen) == 1  # one local ffmpeg, no yt-dlp download step
        assert "lavfi" in seen[0]
        assert not any("yt-dlp" in part for cmd in seen for part in cmd)

    @pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
    def test_frame_returns_real_jpeg_with_real_ffmpeg(self, client, video, fake_media):
        resp = client.get(f"/api/videos/{video.id}/frame?t=1")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.content[:3] == b"\xff\xd8\xff"  # JPEG magic bytes
