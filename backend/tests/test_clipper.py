"""Tests for worker/clipper.py: error classification and command construction."""

import subprocess
from types import SimpleNamespace

import pytest

from worker import clipper
from worker.clipper import ClipExtractionError, classify_extraction_error, extract_clip

SOURCE_URL = "https://www.youtube.com/watch?v=abc123"


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------

PERMANENT_STDERR = [
    "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable. This video has been removed by the uploader",
    "ERROR: [youtube] abc: Video unavailable. This video is no longer available",
    "ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video",
    "ERROR: [youtube] abc: Join this channel to get access to members-only content",
    "ERROR: [twitch:vod] 123: This video is subscriber-only",
    "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate",
    "ERROR: [youtube] abc: This video is age-restricted",
    "ERROR: [youtube] abc: The uploader has not made this video available in your country",
    "ERROR: Unsupported URL: https://example.com/not-a-video",
    "ERROR: [twitch:vod] 999: Video 999 does not exist",
]

RETRYABLE_STDERR = [
    "ERROR: unable to download video data: HTTP Error 403: Forbidden",
    "ERROR: HTTP Error 429: Too Many Requests",
    "ERROR: HTTP Error 500: Internal Server Error",
    "ERROR: HTTP Error 503: Service Unavailable",
    "ERROR: [Errno 104] Connection reset by peer",
    "ERROR: [Errno 111] Connection refused",
    "ERROR: [Errno -3] Temporary failure in name resolution",
    "ERROR: fragment 3 not found, unable to continue",
    "ERROR: Giving up after 10 fragment retries",
    "",  # empty stderr: unknown -> retryable by default
    "ERROR: some brand new failure mode nobody has seen before",
]


@pytest.mark.parametrize("stderr", PERMANENT_STDERR)
def test_permanent_errors_are_not_retryable(stderr):
    retryable, reason = classify_extraction_error(stderr)
    assert retryable is False
    assert reason  # sanitized, human-readable
    assert "ERROR:" not in reason  # raw stderr must not leak into the reason


@pytest.mark.parametrize("stderr", RETRYABLE_STDERR)
def test_transient_and_unknown_errors_are_retryable(stderr):
    retryable, _ = classify_extraction_error(stderr)
    assert retryable is True


def test_timeout_raises_retryable_error(monkeypatch, tmp_path):
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(clipper.subprocess, "run", fake_run)
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, 0.0, 10.0, tmp_path)
    assert exc_info.value.retryable is True


def test_permanent_failure_keeps_stderr_tail_but_not_in_message(monkeypatch, tmp_path):
    stderr = "some earlier noise\nERROR: [youtube] abc: Video unavailable"

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr=stderr)

    monkeypatch.setattr(clipper.subprocess, "run", fake_run)
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, 0.0, 10.0, tmp_path)
    exc = exc_info.value
    assert exc.retryable is False
    assert "Video unavailable" in str(exc)
    assert "ERROR:" not in str(exc)  # message is sanitized
    assert "ERROR: [youtube] abc: Video unavailable" in exc.stderr_tail  # raw kept for logs


# ---------------------------------------------------------------------------
# Command construction
# ---------------------------------------------------------------------------


def test_command_construction(monkeypatch, tmp_path):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        (tmp_path / "clip.mp4").write_bytes(b"\x00")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(clipper.subprocess, "run", fake_run)
    output = extract_clip(SOURCE_URL, 12.5, 47.25, tmp_path)

    cmd = captured["cmd"]
    assert isinstance(cmd, list)  # argv list, never a shell string
    assert cmd[0] == "yt-dlp"
    assert cmd[-1] == SOURCE_URL  # URL is the last argument

    section_idx = cmd.index("--download-sections")
    assert cmd[section_idx + 1] == "*12.500-47.250"

    args_idx = cmd.index("--downloader-args")
    assert cmd[args_idx + 1] == "ffmpeg_o:-preset veryfast -movflags +faststart"

    assert "--force-keyframes-at-cuts" in cmd  # still present until P0-8 step 2

    assert "shell" not in captured["kwargs"]  # never shell=True
    assert output == tmp_path / "clip.mp4"
