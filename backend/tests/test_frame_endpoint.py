"""Preview-frame endpoint: happy path, validation, busy/rate-limit, argv safety.

The yt-dlp/ffmpeg grab helper is mocked (or its subprocess.run faked) so no
real network or subprocess runs.
"""

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.ytdlp as ytdlp
from app.config import get_settings
from app.models import Video
from app.ratelimit import reset_all_limiters
from app.ytdlp import FrameGrabError, ResolverBusyError

JPEG_BYTES = b"\xff\xd8\xff\xe0fake-jpeg-payload"
WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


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
        source_url=WATCH_URL,
        title="Test video",
        duration_seconds=600.0,
    )
    db_session.add(video)
    db_session.commit()
    return video


@pytest.fixture()
def fake_grab(monkeypatch):
    """Replace the route's grab helper with a recording stub."""
    calls: list[tuple[str, float]] = []

    def grab(url, t, timeout=None):
        calls.append((url, t))
        return JPEG_BYTES

    monkeypatch.setattr("app.routes.videos.grab_frame", grab)
    return calls


def _frame_url(video: Video, t: float | str = 10) -> str:
    return f"/api/videos/{video.id}/frame?t={t}"


class TestFrameEndpoint:
    def test_happy_path_returns_jpeg(self, client, video, fake_grab):
        resp = client.get(_frame_url(video, 12.5))
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.headers["cache-control"] == "private, max-age=300"
        assert resp.content == JPEG_BYTES
        assert fake_grab == [(WATCH_URL, 12.5)]

    def test_unknown_video_is_404(self, client, fake_grab):
        resp = client.get("/api/videos/no-such-id/frame?t=1")
        assert resp.status_code == 404
        assert fake_grab == []

    def test_t_past_duration_is_422(self, client, video, fake_grab):
        resp = client.get(_frame_url(video, 601))
        assert resp.status_code == 422
        assert fake_grab == []

    def test_negative_t_is_422(self, client, video, fake_grab):
        resp = client.get(_frame_url(video, -1))
        assert resp.status_code == 422
        assert fake_grab == []

    @pytest.mark.parametrize("bad_t", ["inf", "nan", "abc"])
    def test_non_finite_t_is_422(self, client, video, fake_grab, bad_t):
        resp = client.get(_frame_url(video, bad_t))
        assert resp.status_code == 422
        assert fake_grab == []

    def test_busy_grabber_maps_to_503(self, client, video, monkeypatch):
        def busy(url, t, timeout=None):
            raise ResolverBusyError("Frame grabber busy, try again shortly")

        monkeypatch.setattr("app.routes.videos.grab_frame", busy)
        resp = client.get(_frame_url(video))
        assert resp.status_code == 503
        assert "Retry-After" in resp.headers

    def test_grab_failure_maps_to_422_sanitized(self, client, video, monkeypatch):
        def fail(url, t, timeout=None):
            raise FrameGrabError("Video is private")

        monkeypatch.setattr("app.routes.videos.grab_frame", fail)
        resp = client.get(_frame_url(video))
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Video is private"

    def test_per_ip_rate_limit_is_429(self, client, video, fake_grab, monkeypatch):
        monkeypatch.setattr(get_settings(), "frame_grab_rate_per_min", 3)
        headers = {"X-Forwarded-For": "203.0.113.5"}
        for _ in range(3):
            assert client.get(_frame_url(video), headers=headers).status_code == 200
        resp = client.get(_frame_url(video), headers=headers)
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1
        # A different IP still has budget.
        other = client.get(_frame_url(video), headers={"X-Forwarded-For": "198.51.100.7"})
        assert other.status_code == 200


class TestFrameCommandBuilders:
    def test_download_cmd_is_argv_with_url_after_double_dash(self):
        cmd = ytdlp.build_frame_download_cmd(WATCH_URL, 12.5, "/tmp/x/segment.%(ext)s")
        assert isinstance(cmd, list)  # argv list, never a shell string
        assert all(isinstance(part, str) for part in cmd)
        assert cmd[0] == "yt-dlp"
        # URL is the last element, immediately after "--", so a hostile URL
        # can never be parsed as an option.
        assert cmd[-1] == WATCH_URL
        assert cmd[-2] == "--"
        assert cmd.index("--") == len(cmd) - 2

    def test_download_cmd_requests_half_second_720p_section(self):
        cmd = ytdlp.build_frame_download_cmd(WATCH_URL, 12.5, "/tmp/x/segment.%(ext)s")
        assert cmd[cmd.index("--download-sections") + 1] == "*12.500-13.000"
        assert "height<=720" in cmd[cmd.index("-f") + 1]
        assert "--no-playlist" in cmd

    def test_extract_cmd_takes_one_frame(self):
        cmd = ytdlp.build_frame_extract_cmd("/tmp/x/segment.mp4", "/tmp/x/frame.jpg")
        assert isinstance(cmd, list)
        assert cmd[0] == "ffmpeg"
        assert cmd[cmd.index("-frames:v") + 1] == "1"
        assert cmd[-1] == "/tmp/x/frame.jpg"
        assert cmd[cmd.index("-i") + 1] == "/tmp/x/segment.mp4"


class TestGrabFrameHelper:
    """grab_frame internals with subprocess.run faked (no real processes)."""

    def test_returns_jpeg_bytes_and_passes_url_safely(self, monkeypatch):
        seen: list[list[str]] = []

        def fake_run(cmd, capture_output, text, timeout):
            seen.append(cmd)
            if cmd[0] == "yt-dlp":
                out = cmd[cmd.index("-o") + 1].replace("%(ext)s", "mp4")
                Path(out).write_bytes(b"fake-media")
            elif cmd[0] == "ffmpeg":
                Path(cmd[-1]).write_bytes(JPEG_BYTES)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
        assert ytdlp.grab_frame(WATCH_URL, 12.5) == JPEG_BYTES

        ytdlp_cmd, ffmpeg_cmd = seen
        assert ytdlp_cmd[-2:] == ["--", WATCH_URL]
        assert ffmpeg_cmd[0] == "ffmpeg"
        # Temp artifacts are cleaned up with the temp dir.
        assert not Path(ffmpeg_cmd[-1]).exists()

    def test_download_failure_maps_to_sanitized_error(self, monkeypatch):
        def fake_run(cmd, capture_output, text, timeout):
            return SimpleNamespace(
                returncode=1, stdout="", stderr="ERROR: Private video, sign in"
            )

        monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
        with pytest.raises(FrameGrabError) as excinfo:
            ytdlp.grab_frame(WATCH_URL, 5)
        # Sanitized marker mapping, never raw stderr.
        assert str(excinfo.value) == "Video is private"
        assert "sign in" not in str(excinfo.value)

    def test_semaphore_exhausted_raises_busy(self, monkeypatch):
        semaphore = threading.Semaphore(1)
        monkeypatch.setattr(ytdlp, "_frame_semaphore", semaphore)
        monkeypatch.setattr(ytdlp, "_FRAME_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS", 0.05)

        assert semaphore.acquire(blocking=False)  # exhaust it
        try:
            with pytest.raises(ResolverBusyError):
                ytdlp.grab_frame(WATCH_URL, 5)
        finally:
            semaphore.release()

    def test_semaphore_released_after_failure(self, monkeypatch):
        semaphore = threading.Semaphore(1)
        monkeypatch.setattr(ytdlp, "_frame_semaphore", semaphore)

        def fake_run(cmd, capture_output, text, timeout):
            return SimpleNamespace(returncode=1, stdout="", stderr="boom")

        monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
        with pytest.raises(FrameGrabError):
            ytdlp.grab_frame(WATCH_URL, 5)
        # The slot must be free again for the next caller.
        assert semaphore.acquire(blocking=False)
        semaphore.release()
