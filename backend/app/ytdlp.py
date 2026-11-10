"""Video URL validation and metadata resolution via yt-dlp.

URL validation accepts SINGLE-VIDEO shapes only (P0-7): channel, playlist,
search, clip and live-page URLs are rejected before yt-dlp ever runs, since
``--dump-single-json`` would otherwise enumerate entire collections.
"""

import json
import logging
import os
import re
import subprocess
import tempfile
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
        # Livestream permalink; past streams (VODs) are the common clip source.
        # A stream that is still live is rejected after resolve (is_live).
        Platform.youtube,
        re.compile(
            r"^https?://(?:www\.|m\.)?youtube\.com/live/([A-Za-z0-9_-]{5,32})(?:[/?#]|$)", re.I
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


class FrameGrabError(RuntimeError):
    """A preview-frame grab failed for a user-explainable reason (HTTP 422)."""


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
    if settings.fake_media:
        # E2E test seam (FAKE_MEDIA=1): deterministic metadata, no subprocess.
        _, source_id = parse_video_url(url)
        return {
            "id": source_id,
            "title": f"Fake Video {source_id}",
            "duration": 300,
            "channel": "Fake Channel",
            "thumbnail": None,
        }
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


# Preview-frame grabs spawn yt-dlp AND ffmpeg, so they get their own (tighter)
# semaphore instead of sharing the metadata one — a burst of region-editor
# scrubs must not starve URL resolution, and vice versa.
_frame_semaphore: threading.Semaphore | None = None
_frame_semaphore_init_lock = threading.Lock()
_FRAME_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS = 1.0

# How much media to pull around the requested timestamp. yt-dlp cuts at the
# previous keyframe anyway, so a short window keeps the partial download small
# while guaranteeing at least one decodable frame.
_FRAME_SECTION_SECONDS = 0.5


def _frame_grab_semaphore() -> threading.Semaphore:
    global _frame_semaphore
    if _frame_semaphore is None:
        with _frame_semaphore_init_lock:
            if _frame_semaphore is None:
                _frame_semaphore = threading.Semaphore(get_settings().frame_grab_concurrency)
    return _frame_semaphore


def build_frame_download_cmd(url: str, t: float, output_template: str) -> list[str]:
    """yt-dlp argv for a partial (~0.5s) <=720p download around ``t``.

    Argv list only (never shell=True); the user URL always comes after ``--``
    so it can never be parsed as an option.
    """
    return [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        # Video-only stream preferred: a frame grab has no use for audio bytes.
        "-f",
        "bv*[height<=720]/b[height<=720]/bv*/b",
        "--download-sections",
        f"*{t:.3f}-{t + _FRAME_SECTION_SECONDS:.3f}",
        *get_settings().ytdlp_runtime_args(),
        "-o",
        output_template,
        "--",
        url,
    ]


def build_fake_frame_cmd(output_path: str) -> list[str]:
    """ffmpeg argv generating one local testsrc2 JPEG (FAKE_MEDIA seam)."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1280x720:rate=30",
        "-frames:v",
        "1",
        "-q:v",
        "3",
        output_path,
    ]


def _fake_frame(timeout: int) -> bytes:
    """One locally generated JPEG — no yt-dlp, no network (FAKE_MEDIA=1)."""
    with tempfile.TemporaryDirectory(prefix="vidclipper-frame-") as tmpdir:
        frame_path = os.path.join(tmpdir, "frame.jpg")
        cmd = build_fake_frame_cmd(frame_path)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise FrameGrabError("Timed out extracting the preview frame") from exc
        if proc.returncode != 0 or not os.path.exists(frame_path):
            raise FrameGrabError("Could not extract a frame at this timestamp")
        with open(frame_path, "rb") as fh:
            return fh.read()


def build_frame_extract_cmd(input_path: str, output_path: str) -> list[str]:
    """ffmpeg argv extracting one JPEG (<=720p tall) from a media file."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        input_path,
        "-frames:v",
        "1",
        "-q:v",
        "3",
        "-vf",
        "scale=-2:min(720\\,ih)",
        output_path,
    ]


def grab_frame(url: str, t: float, timeout: int | None = None) -> bytes:
    """Fetch a single JPEG frame from ``url`` at ``t`` seconds.

    Partial download (yt-dlp --download-sections) + one-frame ffmpeg extract,
    both bounded by the frame semaphore and a hard subprocess timeout.
    Raises ResolverBusyError (-> 503) or FrameGrabError (-> 422); raw stderr
    goes to logs only, never to callers.
    """
    settings = get_settings()
    if timeout is None:
        timeout = settings.frame_grab_timeout_seconds
    semaphore = _frame_grab_semaphore()
    if not semaphore.acquire(timeout=_FRAME_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS):
        raise ResolverBusyError("Frame grabber busy, try again shortly")
    try:
        if settings.fake_media:
            # ffmpeg still runs (hence inside the semaphore), but locally.
            return _fake_frame(timeout)
        with tempfile.TemporaryDirectory(prefix="vidclipper-frame-") as tmpdir:
            cmd = build_frame_download_cmd(url, t, os.path.join(tmpdir, "segment.%(ext)s"))
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise FrameGrabError("Timed out fetching the preview frame") from exc
            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip()
                logger.warning(
                    "yt-dlp frame download failed for %s at t=%s:\n%s",
                    url,
                    t,
                    "\n".join(stderr.splitlines()[-5:]),
                )
                raise FrameGrabError(sanitize_ytdlp_error(stderr))
            segments = sorted(
                f for f in os.listdir(tmpdir) if f.startswith("segment.")
            )
            if not segments:
                raise FrameGrabError("Could not fetch media for this timestamp")

            frame_path = os.path.join(tmpdir, "frame.jpg")
            extract = build_frame_extract_cmd(os.path.join(tmpdir, segments[0]), frame_path)
            try:
                fproc = subprocess.run(extract, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise FrameGrabError("Timed out extracting the preview frame") from exc
            if fproc.returncode != 0 or not os.path.exists(frame_path):
                logger.warning(
                    "ffmpeg frame extract failed for %s at t=%s:\n%s",
                    url,
                    t,
                    "\n".join((fproc.stderr or "").strip().splitlines()[-5:]),
                )
                raise FrameGrabError("Could not extract a frame at this timestamp")
            with open(frame_path, "rb") as fh:
                return fh.read()
    finally:
        semaphore.release()
