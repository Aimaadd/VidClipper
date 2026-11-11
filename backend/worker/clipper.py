"""Extract a section of a remote video without downloading the whole file.

yt-dlp's --download-sections fetches only the HLS/DASH segments covering the
requested range. All sectioned downloads go through yt-dlp's internal ffmpeg
downloader, which supports two modes:

Copy path (default, P0-8 step 2 + P2 end-trim precision)
    Without --force-keyframes-at-cuts, ffmpeg stream-copies the section:
    near-zero CPU, no generational quality loss. The input-side seek lands on
    the keyframe *before* the requested start, shifting the effective window
    back by up to one GOP, so we pad the section end by SECTION_END_PAD to
    guarantee the requested end is always downloaded.

    The download passes `-copyts` to the output side of ffmpeg so the section
    file preserves ABSOLUTE source timestamps: ffprobe's container start_time
    is then the actual keyframe position K the seek landed on. The final
    local remux (which resets timestamps — no copyts — and adds faststart)
    trims the section with `-t (requested_end - K)`: the input starts at K,
    so keeping (end - K) seconds ends the file exactly at the requested end.
    The start remains up to one GOP early by design.

    If K cannot be probed or looks implausible (some sources remux through an
    intermediate container that resets timestamps), the remux falls back to
    delivering the whole padded window untrimmed — the pre-trim behavior:
    the clip then runs up to SECTION_END_PAD past the requested end but
    always CONTAINS the full requested range.

Local transcode path (codec-gate fallback)
    When the copied section carries non-MP4-native codecs, the ALREADY-
    DOWNLOADED padded section is transcoded locally (libx264 veryfast/crf 23
    + aac + faststart), trimmed with the same (end - K) math. No second
    network download. Only when the local transcode itself fails do we fall
    back to the network re-encode path below.

Re-encode path (last-resort fallback)
    --force-keyframes-at-cuts makes ffmpeg re-encode at the cut points, so
    clips start and end frame-accurately at the cost of a full transcode and
    a second download. Used when the copy download fails retryably or the
    local transcode of a copy download fails.

Fake media path (settings.fake_media, E2E seam)
    Skips yt-dlp entirely and synthesizes a deterministic local clip with
    ffmpeg lavfi (testsrc2 + sine), then runs the same validation flow.
    render_spec is honored: the render pipeline consumes the fake source
    like a downloaded one. Test-only.

Rendered path (render_spec present)
    A RenderSpec always means a re-encode (1080x1920 vertical, or the
    original frame plus a title), so stream copy is never an option: the
    section is downloaded frame-accurately (same command as the re-encode
    fallback), optionally transcribed for captions, then run through one
    local ffmpeg filtergraph encode (worker/render.py, worker/title.py).
"""

import json
import logging
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings
from app.rendering import RenderSpec
from worker import captions, render, title

logger = logging.getLogger(__name__)

# Copy path: extra seconds requested past the requested end. Input-side -ss
# with stream copy starts at the keyframe *before* the start, shifting the
# whole window earlier by up to one GOP; without this padding the clip would
# lose up to a GOP of its ending. 10s covers the GOPs seen in the wild
# (YouTube ~2-5s, Twitch/Kick HLS segment-aligned ~2-10s... capped by segment
# granularity anyway).
SECTION_END_PAD = 10.0

# Duration tolerance for the copy path: the download may exceed
# requested+SECTION_END_PAD by up to one GOP (start keyframe shift), and may
# fall short when the padded end runs past the source's end.
GOP_TOLERANCE_SECONDS = 6.0

# After the end-trim, the delivered duration is requested + (start - K) where
# K is the start keyframe: at most one GOP over, and only marginally under
# (packet rounding). Trimming is only attempted when the computed shift fits
# these bounds; otherwise the untrimmed padded window is delivered.
TRIM_UNDER_TOLERANCE_SECONDS = 0.5

# Duration tolerance on the re-encode path (frame-accurate cuts).
DURATION_TOLERANCE_SECONDS = 2.0

# P1-2 size guardrails.
MAX_OUTPUT_BYTES = 2 * 1024**3  # permanent failure above this
MIN_FREE_DISK_BYTES = 3 * 1024**3  # refuse to start a job below this

# P1-4 process management: SIGTERM the process group on timeout, escalate to
# SIGKILL after this grace period so no ffmpeg grandchild survives.
KILL_GRACE_SECONDS = 10.0
TRIM_TIMEOUT_SECONDS = 120
PROBE_TIMEOUT_SECONDS = 60
# Local transcode of an already-downloaded section (codec-gate fallback):
# CPU-bound x264 veryfast of <= 5min+pad of video on a small task.
LOCAL_TRANSCODE_TIMEOUT_SECONDS = 600
THUMBNAIL_TIMEOUT_SECONDS = 30
FAKE_MEDIA_TIMEOUT_SECONDS = 120

# Fake media seam: cap the synthesized clip so E2E runs stay fast.
FAKE_MEDIA_MAX_SECONDS = 10.0

# Input-side ffmpeg args (P1-4): retry dropped HTTP(S) connections instead of
# failing the whole job on a single reset mid-segment.
FFMPEG_INPUT_ARGS = "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
# Output-side ffmpeg args.
# Copy download: -copyts preserves ABSOLUTE source timestamps in the section
# file so the container start_time reveals the keyframe position K the seek
# landed on (the end-trim math needs it). faststart is deliberately NOT set
# here — the final local remux resets timestamps and adds faststart.
FFMPEG_OUTPUT_ARGS_COPY = "ffmpeg_o:-copyts"
# Re-encode download: +faststart moves the moov atom to the front so clips
# are streamable before full download; veryfast bounds the encode cost.
FFMPEG_OUTPUT_ARGS_REENCODE = "ffmpeg_o:-preset veryfast -movflags +faststart"

# Copy path format selection: first choice hard-requires MP4-native codecs
# (avc1=h264 video, mp4a=aac audio) so the stream-copied MP4 plays in every
# browser; later alternatives relax the constraint rather than fail the
# download outright (the ffprobe codec gate below decides whether the result
# is copyable or needs the re-encode fallback).
COPY_FORMAT = (
    "bv*[vcodec^=avc1][height<=1080]+ba[acodec^=mp4a]"
    "/bv*[height<=1080]+ba/b[height<=1080]/b"
)
# Muxed-HLS providers (Twitch/Kick): every rendition already carries audio,
# so prefer the muxed variant outright — a bv*+ba selection would fetch the
# audio-only rendition a second time for bytes we already have (P2-9).
MUXED_COPY_FORMAT = "b[height<=1080]/bv*[height<=1080]+ba/b"
# Platforms whose HLS renditions are muxed (video+audio in one stream).
MUXED_HLS_PLATFORMS = frozenset({"twitch", "kick"})
# -S biases yt-dlp's sort inside each -f alternative: cap resolution at 1080,
# then prefer h264 video and aac audio. This steers even the relaxed fallback
# alternatives toward copyable codecs (e.g. picks avc1 over vp9 when YouTube
# offers both at the same height), maximizing how often the copy path sticks.
FORMAT_SORT = "res:1080,vcodec:h264,acodec:aac"

# Re-encode path: everything is transcoded to h264/aac afterwards, but the
# download still goes through FORMAT_SORT. Unsorted, yt-dlp can rank an
# experimental YouTube VP9 HLS rendition highest, and cutting a section out
# of it yields audio only ("Produced clip has no video stream").
REENCODE_FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/b"

# Codecs that stream-copy cleanly into MP4 and play in all modern browsers.
MP4_SAFE_VIDEO_CODECS = frozenset({"h264"})
MP4_SAFE_AUDIO_CODECS = frozenset({"aac"})

# Markers indicating the source can never be extracted, no matter how many
# times we retry: the video is gone, gated, or the URL is not a video at all.
# Matched case-insensitively against yt-dlp stderr. Anything not matched here
# is treated as retryable (network blips, 403/429/5xx, fragment errors, DNS).
_PERMANENT_ERROR_MARKERS: tuple[tuple[str, str], ...] = (
    ("live stream recording is not available", "This livestream has no recording to clip yet"),
    ("video unavailable", "Video unavailable"),
    ("has been removed", "Video unavailable"),
    ("has been deleted", "Video unavailable"),
    ("no longer available", "Video unavailable"),
    ("private video", "Video is private"),
    ("members-only", "Video is members-only"),
    ("members only", "Video is members-only"),
    ("subscriber-only", "Video is subscriber-only"),
    ("subscribers-only", "Video is subscriber-only"),
    ("age-restricted", "Video is age-restricted"),
    ("sign in to confirm your age", "Video is age-restricted"),
    ("confirm your age", "Video is age-restricted"),
    # Covers both "not available in your country" and yt-dlp's
    # "The uploader has not made this video available in your country".
    ("available in your country", "Video is not available in this region"),
    ("blocked it in your country", "Video is not available in this region"),
    ("geo restriction", "Video is not available in this region"),
    ("geo-restricted", "Video is not available in this region"),
    ("unsupported url", "Unsupported video URL"),
    ("is not a valid url", "Unsupported video URL"),
    ("does not exist", "Video does not exist"),
)


class ClipExtractionError(RuntimeError):
    """Extraction failed.

    ``retryable`` drives the worker's queue handling: retryable errors requeue
    the job with a backoff delay; permanent errors fail it. ``stderr_tail`` keeps the raw yt-dlp
    stderr for logs only — it must never be stored in user-visible fields.
    """

    def __init__(self, message: str, *, retryable: bool = True, stderr_tail: str = ""):
        super().__init__(message)
        self.retryable = retryable
        self.stderr_tail = stderr_tail


class _CopyPathUnsuitable(Exception):
    """Internal: the copy download succeeded but its output cannot be
    delivered as-is (non-MP4-native codecs). Carries the downloaded section
    so the caller can transcode it locally instead of re-downloading."""

    def __init__(
        self,
        reason: str,
        *,
        section: Path,
        trim_seconds: float | None,
        download_seconds: float,
    ):
        super().__init__(reason)
        self.section = section
        self.trim_seconds = trim_seconds
        self.download_seconds = download_seconds


@dataclass
class ExtractionResult:
    """What extract_clip produced, plus the fields the job summary logs."""

    output: Path
    mode: str  # "copy" | "transcode" | "reencode" | "vertical" | "fake"
    download_seconds: float
    process_seconds: float
    output_bytes: int
    # Vertical path only: whether speech was found and captions were burned,
    # and how long transcription took. None/False on the passthrough paths.
    transcribed: bool = False
    transcribe_seconds: float | None = None


@dataclass
class _ProbeInfo:
    duration: float
    video_codecs: list[str]
    audio_codecs: list[str]
    size_bytes: int
    # Dimensions of the first video stream; None when ffprobe omits them.
    width: int | None = None
    height: int | None = None
    # Container start_time; under -copyts this is the absolute source
    # timestamp of the first packet (the keyframe position K). None when
    # ffprobe omits it or it fails to parse.
    start_time: float | None = None


def classify_extraction_error(stderr: str) -> tuple[bool, str]:
    """Classify yt-dlp stderr into (retryable, sanitized reason).

    Unknown errors default to retryable so transient provider hiccups get the
    benefit of a retry; only clearly-permanent failures short-circuit.
    """
    lowered = stderr.lower()
    for marker, reason in _PERMANENT_ERROR_MARKERS:
        if marker in lowered:
            return False, reason
    return True, "Clip extraction failed, will retry"


# ---------------------------------------------------------------------------
# Subprocess management (P1-4)
# ---------------------------------------------------------------------------


def _run_process(
    cmd: list[str], timeout: float, kill_grace: float = KILL_GRACE_SECONDS
) -> tuple[int, str, str]:
    """Run cmd in its own process group and return (returncode, stdout, stderr).

    On timeout the *whole group* is SIGTERMed and, after ``kill_grace``
    seconds, SIGKILLed — subprocess.run(timeout=) only kills the direct child
    and would orphan yt-dlp's ffmpeg grandchild. Re-raises TimeoutExpired.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc, kill_grace)
        raise
    return proc.returncode, stdout or "", stderr or ""


def _terminate_process_group(proc: subprocess.Popen, kill_grace: float) -> None:
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=kill_grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            logger.error("Process group of pid %s survived SIGKILL", proc.pid)


def _run_ytdlp(cmd: list[str], timeout: float) -> float:
    """Run a yt-dlp command; return wall seconds. Raises ClipExtractionError."""
    logger.info("Running: %s", " ".join(cmd))
    started = time.monotonic()
    try:
        returncode, _, stderr = _run_process(cmd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Clip extraction timed out", retryable=True) from exc
    if returncode != 0:
        stderr = stderr.strip()
        tail = "\n".join(stderr.splitlines()[-5:])
        retryable, reason = classify_extraction_error(stderr)
        logger.error(
            "yt-dlp failed (retryable=%s): %s\nstderr tail:\n%s", retryable, reason, tail
        )
        raise ClipExtractionError(reason, retryable=retryable, stderr_tail=tail)
    return time.monotonic() - started


# ---------------------------------------------------------------------------
# Output validation (P1-2)
# ---------------------------------------------------------------------------


def _probe_output(path: Path) -> _ProbeInfo:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        returncode, stdout, stderr = _run_process(cmd, timeout=PROBE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Clip validation timed out", retryable=True) from exc
    if returncode != 0:
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError(
            "Produced clip is not readable", retryable=True, stderr_tail=tail
        )
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ClipExtractionError("Produced clip is not readable", retryable=True) from exc
    streams = payload.get("streams", [])
    fmt = payload.get("format", {})
    try:
        duration = float(fmt.get("duration", 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    start_time: float | None
    try:
        start_time = float(fmt["start_time"])
    except (KeyError, TypeError, ValueError):
        start_time = None
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    first_video = video_streams[0] if video_streams else {}
    return _ProbeInfo(
        duration=duration,
        video_codecs=[s.get("codec_name", "") for s in video_streams],
        audio_codecs=[
            s.get("codec_name", "") for s in streams if s.get("codec_type") == "audio"
        ],
        size_bytes=path.stat().st_size,
        width=first_video.get("width"),
        height=first_video.get("height"),
        start_time=start_time,
    )


def _validate_output(
    path: Path,
    expected_duration: float,
    *,
    under_tolerance: float,
    over_tolerance: float,
) -> _ProbeInfo:
    """ffprobe gate: streams present, duration plausible, size within bounds.

    Truncated/broken downloads are transient (retryable=True); only an
    oversized output is permanent — retrying would produce the same bytes.
    """
    if not path.exists() or path.stat().st_size == 0:
        raise ClipExtractionError("Produced clip is empty", retryable=True)
    if path.stat().st_size > MAX_OUTPUT_BYTES:
        raise ClipExtractionError(
            "Produced clip exceeds the maximum output size", retryable=False
        )
    info = _probe_output(path)
    if not info.video_codecs:
        raise ClipExtractionError("Produced clip has no video stream", retryable=True)
    if not info.audio_codecs:
        # Some sources genuinely have no audio track; deliver video-only but
        # leave a trace so truncated-audio regressions are diagnosable.
        logger.warning("Produced clip %s has no audio stream; delivering video-only", path)
    if not (
        expected_duration - under_tolerance
        <= info.duration
        <= expected_duration + over_tolerance
    ):
        raise ClipExtractionError(
            f"Produced clip duration {info.duration:.1f}s is outside the expected "
            f"{expected_duration:.1f}s (+{over_tolerance:.0f}/-{under_tolerance:.0f}s)",
            retryable=True,
        )
    return info


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def extract_clip(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int = 600,
    render_spec: RenderSpec | None = None,
    platform: str | None = None,
) -> ExtractionResult:
    """Download only [start, end] of the source video and return the result.

    With no render_spec: tries the stream-copy path first (fast, no quality
    loss, start may be up to one GOP early, end trimmed to the requested
    end); a codec miss transcodes the already-downloaded section locally; the
    network re-encode path is the last resort. Permanent failures (video
    gone, oversized output) are raised immediately.

    With a render_spec: always downloads real frames (frame-accurate section,
    never stream copy) and re-encodes: a 1080x1920 vertical render, or the
    original frame for the `original` layout, with burned-in captions and/or
    a title.

    ``platform`` (clip.video.platform) picks the copy-path format selector:
    muxed-HLS providers (Twitch/Kick) prefer the muxed variant to avoid
    double-fetching audio. None falls back to the YouTube-style selector.

    With settings.fake_media: no yt-dlp at all — a deterministic lavfi clip
    is synthesized locally and follows the same validation flow.
    """
    free_bytes = shutil.disk_usage(output_dir).free
    if free_bytes < MIN_FREE_DISK_BYTES:
        logger.error(
            "Refusing job: %d bytes free on %s, need %d",
            free_bytes, output_dir, MIN_FREE_DISK_BYTES,
        )
        # Retryable: disk pressure is local to this worker; a redelivery may
        # land on a healthy one.
        raise ClipExtractionError("Worker is out of disk space", retryable=True)

    fake = get_settings().fake_media

    if render_spec is not None:
        return _extract_rendered(
            source_url, start_seconds, end_seconds, output_dir, timeout, render_spec,
            fake=fake,
        )

    if fake:
        return _extract_fake(start_seconds, end_seconds, output_dir)

    try:
        return _extract_copy(
            source_url, start_seconds, end_seconds, output_dir, timeout, platform
        )
    except _CopyPathUnsuitable as exc:
        logger.info(
            "Copy path unsuitable (%s); transcoding the downloaded section locally", exc
        )
        try:
            return _transcode_section(
                exc.section,
                exc.trim_seconds,
                output_dir,
                end_seconds - start_seconds,
                exc.download_seconds,
            )
        except ClipExtractionError as transcode_exc:
            if not transcode_exc.retryable:
                raise
            logger.warning(
                "Local transcode failed (%s); falling back to network re-encode",
                transcode_exc,
            )
    except ClipExtractionError as exc:
        if not exc.retryable:
            raise
        logger.warning("Copy path failed (%s); retrying once with re-encode", exc)
    return _extract_reencode(source_url, start_seconds, end_seconds, output_dir, timeout)


def _copy_format_for(platform: str | None) -> str:
    if platform in MUXED_HLS_PLATFORMS:
        return MUXED_COPY_FORMAT
    return COPY_FORMAT


def _copy_trim_seconds(
    start_seconds: float, end_seconds: float, section_start_time: float | None
) -> float | None:
    """`-t` value that makes the copied section end at the requested end.

    The section was downloaded with -copyts, so its container start_time is
    the absolute keyframe position K the input seek landed on (0..1 GOP
    before the requested start). Keeping (requested_end - K) seconds from an
    input that starts at K ends the output exactly at the requested end.

    Returns None (deliver the padded window untrimmed) when K is missing or
    implausible: a start_time after the requested start, or one so far ahead
    of it that timestamps were evidently reset (e.g. an intermediate remux),
    would make the trim cut the requested ending or blow the duration gate.
    """
    if section_start_time is None:
        return None
    shift = start_seconds - section_start_time  # keyframe shift, ideally 0..1 GOP
    if not (-TRIM_UNDER_TOLERANCE_SECONDS <= shift <= GOP_TOLERANCE_SECONDS):
        return None
    trim = end_seconds - section_start_time
    if trim <= 0:
        return None
    return trim


def _extract_copy(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
    platform: str | None = None,
) -> ExtractionResult:
    requested = end_seconds - start_seconds
    # Pad the end so the GOP-shifted window still contains the requested end;
    # the final remux trims it back to the requested end (see docstring).
    section = f"*{start_seconds:.3f}-{end_seconds + SECTION_END_PAD:.3f}"
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "--download-sections", section,
        "-f", _copy_format_for(platform),
        "-S", FORMAT_SORT,
        "--merge-output-format", "mp4",
        "--remux-video", "mp4",
        "--downloader-args", FFMPEG_INPUT_ARGS,
        "--downloader-args", FFMPEG_OUTPUT_ARGS_COPY,
        "-o", str(output_dir / "section.%(ext)s"),
        # PO token provider / operator overrides (P0-6); empty by default.
        *get_settings().ytdlp_runtime_args(),
        "--",
        source_url,
    ]
    download_seconds = _run_ytdlp(cmd, timeout)

    process_started = time.monotonic()
    downloaded = _locate_output(output_dir, "section")
    info = _validate_output(
        downloaded,
        requested,
        under_tolerance=GOP_TOLERANCE_SECONDS,
        over_tolerance=SECTION_END_PAD + GOP_TOLERANCE_SECONDS,
    )
    trim_seconds = _copy_trim_seconds(start_seconds, end_seconds, info.start_time)
    if trim_seconds is None:
        logger.warning(
            "Section start_time unusable (start_time=%s); delivering the padded "
            "window untrimmed",
            info.start_time,
        )
    if not (
        set(info.video_codecs) <= MP4_SAFE_VIDEO_CODECS
        and set(info.audio_codecs) <= MP4_SAFE_AUDIO_CODECS
    ):
        raise _CopyPathUnsuitable(
            f"codecs video={info.video_codecs} audio={info.audio_codecs}",
            section=downloaded,
            trim_seconds=trim_seconds,
            download_seconds=download_seconds,
        )
    output = _remux_faststart(downloaded, output_dir / "clip.mp4", trim_seconds)
    _validate_trimmed_output(output, requested, trim_seconds)
    return ExtractionResult(
        output=output,
        mode="copy",
        download_seconds=download_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
    )


def _validate_trimmed_output(
    output: Path, requested: float, trim_seconds: float | None
) -> _ProbeInfo:
    """Duration gate for the copy/local-transcode outputs.

    Trimmed: the clip ends at the requested end and starts <= 1 GOP early,
    so duration must sit in [requested - 0.5s, requested + GOP tolerance].
    Untrimmed fallback: the whole padded window is delivered (pre-trim
    behavior), so the wide pre-existing tolerance applies.
    """
    if trim_seconds is not None:
        return _validate_output(
            output,
            requested,
            under_tolerance=TRIM_UNDER_TOLERANCE_SECONDS,
            over_tolerance=GOP_TOLERANCE_SECONDS,
        )
    return _validate_output(
        output,
        requested,
        under_tolerance=GOP_TOLERANCE_SECONDS,
        over_tolerance=SECTION_END_PAD + GOP_TOLERANCE_SECONDS,
    )


def _transcode_section(
    section: Path,
    trim_seconds: float | None,
    output_dir: Path,
    requested: float,
    download_seconds: float,
) -> ExtractionResult:
    """Codec-gate fallback: transcode the already-downloaded padded section
    locally instead of re-downloading it through the network re-encode path.
    Same trim math as the copy remux; halves bandwidth/latency on codec
    misses (P2)."""
    process_started = time.monotonic()
    output = output_dir / "clip.mp4"
    cmd = ["ffmpeg", "-y", "-i", str(section)]
    if trim_seconds is not None:
        cmd += ["-t", f"{trim_seconds:.3f}"]
    cmd += [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "23",
        "-c:a", "aac",
        "-movflags", "+faststart",
        str(output),
    ]
    try:
        returncode, _, stderr = _run_process(cmd, timeout=LOCAL_TRANSCODE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Local transcode timed out", retryable=True) from exc
    if returncode != 0 or not output.exists():
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError(
            "Local transcode failed", retryable=True, stderr_tail=tail
        )
    _validate_trimmed_output(output, requested, trim_seconds)
    return ExtractionResult(
        output=output,
        mode="transcode",
        download_seconds=download_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
    )


def _download_section_frames(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
    stem: str,
) -> tuple[Path, float]:
    """Frame-accurate section download (real frames, never stream copy).

    Shared by the re-encode fallback and the vertical render path. Returns
    (downloaded mp4 path, download wall seconds).
    """
    # Frame-accurate: --force-keyframes-at-cuts re-encodes at the cut points,
    # so no padding/trim is needed.
    section = f"*{start_seconds:.3f}-{end_seconds:.3f}"
    stale = output_dir / f"{stem}.mp4"
    if stale.exists():
        stale.unlink()  # stale artifact from a failed earlier attempt
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "--download-sections", section,
        "--force-keyframes-at-cuts",
        "-f", REENCODE_FORMAT,
        "-S", FORMAT_SORT,
        "--merge-output-format", "mp4",
        "--remux-video", "mp4",
        "--downloader-args", FFMPEG_INPUT_ARGS,
        "--downloader-args", FFMPEG_OUTPUT_ARGS_REENCODE,
        "-o", str(output_dir / f"{stem}.%(ext)s"),
        # PO token provider / operator overrides (P0-6); empty by default.
        *get_settings().ytdlp_runtime_args(),
        "--",
        source_url,
    ]
    download_seconds = _run_ytdlp(cmd, timeout)
    return _locate_output(output_dir, stem), download_seconds


def _extract_reencode(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
) -> ExtractionResult:
    requested = end_seconds - start_seconds
    output, download_seconds = _download_section_frames(
        source_url, start_seconds, end_seconds, output_dir, timeout, stem="clip"
    )

    process_started = time.monotonic()
    _validate_output(
        output,
        requested,
        under_tolerance=DURATION_TOLERANCE_SECONDS,
        over_tolerance=DURATION_TOLERANCE_SECONDS,
    )
    return ExtractionResult(
        output=output,
        mode="reencode",
        download_seconds=download_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
    )


def _extract_rendered(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
    spec: RenderSpec,
    fake: bool = False,
) -> ExtractionResult:
    """Rendered clip: frame download -> captions/title -> one encode.

    In fake mode the downloaded section is replaced by a synthesized lavfi
    source; the render pipeline consumes it exactly like a real download.
    """
    requested = end_seconds - start_seconds
    if fake:
        source = output_dir / "source.mp4"
        requested = min(requested, FAKE_MEDIA_MAX_SECONDS)
        started = time.monotonic()
        _generate_fake_media(requested, source)
        download_seconds = time.monotonic() - started
    else:
        source, download_seconds = _download_section_frames(
            source_url, start_seconds, end_seconds, output_dir, timeout, stem="source"
        )

    process_started = time.monotonic()
    info = _validate_output(
        source,
        requested,
        under_tolerance=DURATION_TOLERANCE_SECONDS,
        over_tolerance=DURATION_TOLERANCE_SECONDS,
    )
    if not info.width or not info.height:
        raise ClipExtractionError(
            "Could not determine source dimensions", retryable=True
        )

    ass_path: Path | None = None
    transcribed = False
    transcribe_seconds: float | None = None
    if spec.captions.enabled:
        transcribe_started = time.monotonic()
        try:
            ass_path = captions.generate_captions(
                source, spec.captions.preset, output_dir
            )
        except Exception as exc:
            # Model load / inference failures are worker-local and transient
            # (e.g. model download hiccup); no-speech is handled inside
            # generate_captions and returns None instead of raising.
            raise ClipExtractionError(
                "Caption generation failed", retryable=True
            ) from exc
        transcribe_seconds = round(time.monotonic() - transcribe_started, 3)
        transcribed = ass_path is not None

    title_path: Path | None = None
    if spec.title is not None:
        out_w, out_h = render.output_size(spec, info.width, info.height)
        title_path = title.write_title(spec.title, out_w, out_h, output_dir)

    output = output_dir / "clip.mp4"
    cmd = render.build_render_command(
        source, output, spec, info.width, info.height, ass_path, title_path
    )
    logger.info(
        "Rendering clip: layout=%s captions=%s title=%s source=%dx%d",
        spec.layout.value, spec.captions.enabled, spec.title is not None,
        info.width, info.height,
    )
    try:
        returncode, _, stderr = _run_process(
            cmd, timeout=render.RENDER_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Render timed out", retryable=True) from exc
    if returncode != 0 or not output.exists():
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError(
            "Render failed", retryable=True, stderr_tail=tail
        )
    _validate_output(
        output,
        requested,
        under_tolerance=DURATION_TOLERANCE_SECONDS,
        over_tolerance=DURATION_TOLERANCE_SECONDS,
    )
    return ExtractionResult(
        output=output,
        mode="vertical" if spec.is_vertical else "overlay",
        download_seconds=download_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
        transcribed=transcribed,
        transcribe_seconds=transcribe_seconds,
    )


def _remux_faststart(
    source: Path, target: Path, trim_seconds: float | None = None
) -> Path:
    """Final copy-path pass: stream-copy remux with faststart, trimming the
    padded section so it ends at the requested end.

    The section was downloaded with -copyts (absolute timestamps starting at
    the keyframe position K); ``trim_seconds`` is (requested_end - K), so
    `-t` cuts the file exactly at the requested end while the start stays up
    to one GOP early. This pass runs WITHOUT copyts, so ffmpeg resets
    timestamps to start near zero — players never see the absolute offsets.

    trim_seconds=None is the fallback for sources whose section start_time
    could not be probed: the whole padded window is delivered untrimmed
    (pre-trim behavior; always contains the requested range, runs up to
    SECTION_END_PAD long).
    """
    cmd = ["ffmpeg", "-y", "-i", str(source)]
    if trim_seconds is not None:
        cmd += ["-t", f"{trim_seconds:.3f}"]
    cmd += [
        "-c", "copy",
        "-movflags", "+faststart",
        str(target),
    ]
    try:
        returncode, _, stderr = _run_process(cmd, timeout=TRIM_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Clip remux timed out", retryable=True) from exc
    if returncode != 0 or not target.exists():
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError("Failed to remux clip", retryable=True, stderr_tail=tail)
    return target


# ---------------------------------------------------------------------------
# Fake media seam (settings.fake_media, E2E)
# ---------------------------------------------------------------------------


def _generate_fake_media(duration: float, output: Path) -> None:
    """Synthesize a deterministic h264/aac test clip with ffmpeg lavfi."""
    cmd = [
        "ffmpeg",
        "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", f"{duration:.3f}",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-movflags", "+faststart",
        str(output),
    ]
    try:
        returncode, _, stderr = _run_process(cmd, timeout=FAKE_MEDIA_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Fake media generation timed out", retryable=True) from exc
    if returncode != 0 or not output.exists():
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError(
            "Fake media generation failed", retryable=True, stderr_tail=tail
        )


def _extract_fake(
    start_seconds: float, end_seconds: float, output_dir: Path
) -> ExtractionResult:
    """settings.fake_media passthrough path: no yt-dlp, same validation."""
    duration = min(end_seconds - start_seconds, FAKE_MEDIA_MAX_SECONDS)
    started = time.monotonic()
    output = output_dir / "clip.mp4"
    _generate_fake_media(duration, output)
    generate_seconds = time.monotonic() - started

    process_started = time.monotonic()
    _validate_output(
        output,
        duration,
        under_tolerance=DURATION_TOLERANCE_SECONDS,
        over_tolerance=DURATION_TOLERANCE_SECONDS,
    )
    return ExtractionResult(
        output=output,
        mode="fake",
        download_seconds=generate_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
    )


# ---------------------------------------------------------------------------
# Thumbnails (P2-7)
# ---------------------------------------------------------------------------


def generate_thumbnail(clip_path: Path, output_dir: Path) -> Path | None:
    """Poster frame for a finished clip (640px-wide JPEG at t=0.5s).

    Best-effort: any failure (timeout, no frame at 0.5s, broken clip) logs a
    warning and returns None — a missing thumbnail must never fail the job.
    """
    thumb = output_dir / "thumb.jpg"
    cmd = [
        "ffmpeg",
        "-y",
        "-ss", "0.5",
        "-i", str(clip_path),
        "-frames:v", "1",
        "-vf", "scale=640:-2",
        "-q:v", "3",
        str(thumb),
    ]
    try:
        returncode, _, stderr = _run_process(cmd, timeout=THUMBNAIL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("Thumbnail generation timed out; continuing without a poster")
        return None
    except Exception:
        logger.warning(
            "Thumbnail generation errored; continuing without a poster", exc_info=True
        )
        return None
    if returncode != 0 or not thumb.exists() or thumb.stat().st_size == 0:
        tail = "\n".join(stderr.strip().splitlines()[-3:]) if stderr else ""
        logger.warning(
            "Thumbnail generation failed (rc=%s); continuing without a poster\n%s",
            returncode,
            tail,
        )
        return None
    return thumb


def _locate_output(output_dir: Path, stem: str) -> Path:
    output = output_dir / f"{stem}.mp4"
    if output.exists():
        return output
    candidates = list(output_dir.glob(f"{stem}.*"))
    if not candidates:
        raise ClipExtractionError("yt-dlp produced no output file", retryable=True)
    return _remux_to_mp4(candidates[0])


def _remux_to_mp4(source: Path) -> Path:
    target = source.with_suffix(".mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-i", str(source),
        "-c", "copy",
        "-movflags", "+faststart",
        str(target),
    ]
    try:
        returncode, _, _ = _run_process(cmd, timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Failed to remux clip to MP4", retryable=True) from exc
    if returncode != 0 or not target.exists():
        raise ClipExtractionError("Failed to remux clip to MP4")
    return target
