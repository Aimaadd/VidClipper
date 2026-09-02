"""Resolve error sanitization (P1-6): raw yt-dlp stderr never reaches the
HTTP response; failures map to a small set of clean messages."""

from types import SimpleNamespace

import pytest

from app import ytdlp
from app.errors import GENERIC_METADATA_ERROR, sanitize_ytdlp_error
from app.ratelimit import reset_all_limiters

WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


def _failing_run(stderr: str):
    return lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stdout="", stderr=stderr
    )


SANITIZATION_TABLE = [
    (
        "ERROR: [youtube] dQw4w9WgXcQ: Private video. Sign in if you've been granted access",
        "Video is private",
    ),
    ("ERROR: [youtube] dQw4w9WgXcQ: Video unavailable", "Video unavailable"),
    (
        "ERROR: [youtube] abc: This video has been removed by the uploader",
        "Video unavailable",
    ),
    (
        "ERROR: The uploader has not made this video available in your country",
        "Video is not available in this region",
    ),
    (
        "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate",
        "Video is age-restricted",
    ),
    (
        "ERROR: [youtube] abc: Join this channel to get access to members-only content",
        "Video is members-only",
    ),
    ("ERROR: Unsupported URL: https://internal-host.local/admin", "Unsupported video URL"),
    ("ERROR: [twitch] 12345: Video does not exist", "Video does not exist"),
    # Unknown failures collapse to the generic message.
    (
        "ERROR: unable to download webpage: <urlopen error [Errno 111] Connection refused>",
        GENERIC_METADATA_ERROR,
    ),
    ("", GENERIC_METADATA_ERROR),
]


@pytest.mark.parametrize("stderr,expected", SANITIZATION_TABLE)
def test_sanitize_ytdlp_error_table(stderr, expected):
    assert sanitize_ytdlp_error(stderr) == expected


@pytest.mark.parametrize("stderr,expected", SANITIZATION_TABLE)
def test_fetch_metadata_raises_clean_message(monkeypatch, stderr, expected):
    monkeypatch.setattr(ytdlp.subprocess, "run", _failing_run(stderr))
    with pytest.raises(ytdlp.MetadataError) as exc_info:
        ytdlp.fetch_metadata(WATCH_URL)
    assert str(exc_info.value) == expected
    assert "ERROR:" not in str(exc_info.value)


def test_resolve_response_hides_raw_stderr(client, monkeypatch):
    raw = (
        "WARNING: [youtube] some extractor noise /usr/lib/python3.12/site-packages\n"
        "ERROR: [youtube] dQw4w9WgXcQ: Private video. "
        "Sign in if you've been granted access to this video"
    )
    monkeypatch.setattr(ytdlp.subprocess, "run", _failing_run(raw))

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Video is private"
    # No fragment of the raw stderr may leak into the response.
    assert "Sign in" not in resp.text
    assert "ERROR:" not in resp.text
    assert "site-packages" not in resp.text


def test_resolve_unknown_failure_is_generic(client, monkeypatch):
    raw = "ERROR: [youtube] dQw4w9WgXcQ: HTTP Error 500: Internal Server Error at edge-cache-7"
    monkeypatch.setattr(ytdlp.subprocess, "run", _failing_run(raw))

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 422
    assert resp.json()["detail"] == GENERIC_METADATA_ERROR
    assert "edge-cache-7" not in resp.text
