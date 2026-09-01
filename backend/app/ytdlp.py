"""Video URL validation and metadata resolution via yt-dlp."""

import json
import re
import subprocess

from app.models import Platform

_PLATFORM_PATTERNS: list[tuple[Platform, re.Pattern[str]]] = [
    (Platform.youtube, re.compile(r"^https?://(www\.|m\.)?(youtube\.com|youtu\.be)/", re.I)),
    (Platform.twitch, re.compile(r"^https?://(www\.|m\.)?twitch\.tv/", re.I)),
    (Platform.kick, re.compile(r"^https?://(www\.)?kick\.com/", re.I)),
]


class UnsupportedUrlError(ValueError):
    pass


class MetadataError(RuntimeError):
    pass


def detect_platform(url: str) -> Platform:
    for platform, pattern in _PLATFORM_PATTERNS:
        if pattern.match(url):
            return platform
    raise UnsupportedUrlError("Only YouTube, Twitch and Kick URLs are supported")


def fetch_metadata(url: str, timeout: int = 30) -> dict:
    """Run `yt-dlp --dump-json` (metadata only, no download)."""
    cmd = [
        "yt-dlp",
        "--dump-single-json",
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise MetadataError("Timed out fetching video metadata") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise MetadataError(detail[-1] if detail else "Could not fetch video metadata")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MetadataError("Invalid metadata returned for this URL") from exc
