"""Video URL validation and metadata resolution via yt-dlp.

URL validation accepts SINGLE-VIDEO shapes only (P0-7): channel, playlist,
search, clip and live-page URLs are rejected before yt-dlp ever runs, since
``--dump-single-json`` would otherwise enumerate entire collections.
"""

import json
import logging
import re
import subprocess
import threading

from app.config import get_settings
from app.errors import sanitize_ytdlp_error
from app.models import Platform

logger = logging.getLogger(__name__)

# Single-video URL shapes. Each pattern captures the video id, which doubles
# as a cheap cache key hint (Video.source_id) before spawning yt-dlp.
_VIDEO_URL_PATTERNS: list[tuple[Platform, re.Pattern[str]]] = [
    (
        Platform.youtube,
        re.compile(
            r"^https?://(?:www\.|m\.)?youtube\.com/watch\?(?:[^#]*&)?v=([A-Za-z0-9_-]{5,32})(?:[&#]|$)",
            re.I,
        ),
    ),
    (
        Platform.youtube,
        re.compile(r"^https?://(?:www\.|m\.)?youtu\.be/([A-Za-z0-9_-]{5,32})(?:[?#]|$)", re.I),
    ),
    (
        Platform.youtube,
        re.compile(
            r"^https?://(?:www\.|m\.)?youtube\.com/shorts/([A-Za-z0-9_-]{5,32})(?:[/?#]|$)", re.I
        ),
    ),
    (
        Platform.twitch,
        re.compile(r"^https?://(?:www\.|m\.)?twitch\.tv/videos/(\d+)(?:[/?#]|$)", re.I),
    ),
    (
        Platform.kick,
        re.compile(
            # Channel segment must start alphanumeric: rejects "." / ".."
            # path segments while allowing real channel names.
            r"^https?://(?:www\.)?kick\.com/[A-Za-z0-9][A-Za-z0-9_.-]*/videos/([A-Za-z0-9-]+)(?:[/?#]|$)",
            re.I,
        ),
    ),
]

# Host-level recognition, used only to give a clearer rejection message when
# the host is supported but the path is not a single video.
_KNOWN_HOSTS = re.compile(
    r"^https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be|twitch\.tv|kick\.com)/", re.I
)


class UnsupportedUrlError(ValueError):
    pass


class MetadataError(RuntimeError):
    pass


class ResolverBusyError(RuntimeError):
    """Raised when the yt-dlp concurrency semaphore cannot be acquired."""


def parse_video_url(url: str) -> tuple[Platform, str]:
    """Validate a URL against the single-video shapes; return (platform, video id)."""
    for platform, pattern in _VIDEO_URL_PATTERNS:
        match = pattern.match(url)
        if match:
            return platform, match.group(1)
    if _KNOWN_HOSTS.match(url):
        raise UnsupportedUrlError(
            "Provide a direct link to a single video. Channels, playlists, "
            "search results, clips and live pages are not supported."
        )
    raise UnsupportedUrlError("Only YouTube, Twitch and Kick URLs are supported")


def detect_platform(url: str) -> Platform:
    platform, _ = parse_video_url(url)
    return platform


# Bounds concurrent yt-dlp metadata subprocesses per process. A resolve call
# holds ~100-200MB RSS and one thread-pool slot; unbounded concurrency lets a
# request burst exhaust API memory (P0-7).
_semaphore: threading.Semaphore | None = None
_semaphore_init_lock = threading.Lock()
_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS = 1.0


def _metadata_semaphore() -> threading.Semaphore:
    global _semaphore
    if _semaphore is None:
        with _semaphore_init_lock:
            if _semaphore is None:
                _semaphore = threading.Semaphore(get_settings().ytdlp_metadata_concurrency)
    return _semaphore


def fetch_metadata(url: str, timeout: int | None = None) -> dict:
    """Run `yt-dlp --dump-single-json` (metadata only, no download)."""
    settings = get_settings()
    if timeout is None:
        timeout = settings.ytdlp_metadata_timeout_seconds
    cmd = [
        "yt-dlp",
        "--dump-single-json",
        "--no-playlist",
        "--playlist-items",
        "1",
        "--skip-download",
        "--no-warnings",
        # PO token provider / operator overrides (P0-6); empty by default.
        *settings.ytdlp_runtime_args(),
        "--",
        url,
    ]
    semaphore = _metadata_semaphore()
    if not semaphore.acquire(timeout=_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS):
        raise ResolverBusyError("Resolver busy, try again shortly")
    try:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise MetadataError("Timed out fetching video metadata") from exc
    finally:
        semaphore.release()
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        # Raw stderr is reconnaissance-grade detail (extractor names, IPs,
        # internal paths); it goes to logs only, never into the HTTP response.
        logger.warning(
            "yt-dlp metadata fetch failed for %s:\n%s",
            url,
            "\n".join(stderr.splitlines()[-5:]),
        )
        raise MetadataError(sanitize_ytdlp_error(stderr))
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MetadataError("Invalid metadata returned for this URL") from exc
