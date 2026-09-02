"""Extract a section of a remote video without downloading the whole file.

yt-dlp's --download-sections fetches only the HLS/DASH segments covering the
requested range. All sectioned downloads go through yt-dlp's internal ffmpeg
downloader, which supports two modes:

Copy path (default, P0-8 step 2)
    Without --force-keyframes-at-cuts, ffmpeg stream-copies the section:
    near-zero CPU, no generational quality loss. The input-side seek lands on
    the keyframe *before* the requested start, shifting the effective window
    back by up to one GOP. We therefore pad the section end by
    SECTION_END_PAD so the requested end is always downloaded, then remux the
    padded section locally with faststart. The padding is intentionally NOT
    trimmed off: the keyframe shift is unknowable after the remux resets
    timestamps, so trimming to the requested duration would cut up to a GOP
    off the requested ENDING.

    Residual imprecision: the delivered clip starts up to one GOP (typically
    1-6s) before the requested start and runs up to SECTION_END_PAD past the
    requested end — it always CONTAINS the full requested range. Frame-
    accurate cuts require the re-encode path.

Re-encode path (fallback)
    --force-keyframes-at-cuts makes ffmpeg re-encode at the cut points, so
    clips start and end frame-accurately at the cost of a full transcode.
    Used when the copy path fails or produces non-MP4-native codecs.

Vertical render path (render_spec present)
    A RenderSpec always means a 1080x1920 re-encode, so stream copy is never
    an option: the section is downloaded frame-accurately (same command as
    the re-encode fallback), optionally transcribed for captions, then run
    through one local ffmpeg filtergraph encode (worker/render.py).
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
from worker import captions, render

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

# Input-side ffmpeg args (P1-4): retry dropped HTTP(S) connections instead of
# failing the whole job on a single reset mid-segment.
FFMPEG_INPUT_ARGS = "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
# Output-side ffmpeg args. +faststart moves the moov atom to the front so
# clips are streamable before full download. The veryfast preset only matters
# when ffmpeg actually encodes (re-encode path); it is inert under -c copy.
FFMPEG_OUTPUT_ARGS_COPY = "ffmpeg_o:-movflags +faststart"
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
# -S biases yt-dlp's sort inside each -f alternative: cap resolution at 1080,
# then prefer h264 video and aac audio. This steers even the relaxed fallback
# alternatives toward copyable codecs (e.g. picks avc1 over vp9 when YouTube
# offers both at the same height), maximizing how often the copy path sticks.
FORMAT_SORT = "res:1080,vcodec:h264,acodec:aac"

# Re-encode path keeps the pre-P0-8 selection: codecs don't matter because
# everything is transcoded to h264/aac anyway.
REENCODE_FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/b"

# Codecs that stream-copy cleanly into MP4 and play in all modern browsers.
MP4_SAFE_VIDEO_CODECS = frozenset({"h264"})
MP4_SAFE_AUDIO_CODECS = frozenset({"aac"})

# Markers indicating the source can never be extracted, no matter how many
# times we retry: the video is gone, gated, or the URL is not a video at all.
# Matched case-insensitively against yt-dlp stderr. Anything not matched here
# is treated as retryable (network blips, 403/429/5xx, fragment errors, DNS).
_PERMANENT_ERROR_MARKERS: tuple[tuple[str, str], ...] = (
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

    ``retryable`` drives SQS message handling in the worker: retryable errors
    keep the message so the visibility timeout redelivers it; permanent errors
    fail the job and delete the message. ``stderr_tail`` keeps the raw yt-dlp
    stderr for logs only — it must never be stored in user-visible fields.
    """

    def __init__(self, message: str, *, retryable: bool = True, stderr_tail: str = ""):
        super().__init__(message)
        self.retryable = retryable
        self.stderr_tail = stderr_tail


class _CopyPathUnsuitable(Exception):
    """Internal: the copy path succeeded but its output cannot be delivered
    as-is (non-MP4-native codecs); the caller must re-encode instead."""


@dataclass
class ExtractionResult:
    """What extract_clip produced, plus the fields the job summary logs."""

    output: Path
    mode: str  # "copy" | "reencode" | "vertical"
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


def classify_extraction_error(stderr: str) -> tuple[bool, str]:
    """Classify yt-dlp stderr into (retryable, sanitized reason).

    Unknown errors default to retryable so transient provider hiccups get the
    benefit of SQS redelivery; only clearly-permanent failures short-circuit.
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
    try:
        duration = float(payload.get("format", {}).get("duration", 0.0))
    except (TypeError, ValueError):
        duration = 0.0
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
) -> ExtractionResult:
    """Download only [start, end] of the source video and return the result.

    With no render_spec: tries the stream-copy path first (fast, no quality
    loss, start may be up to one GOP early); falls back once to the precise
    re-encode path when the copy path fails retryably or yields non-MP4-native
    codecs. Permanent failures (video gone, oversized output) are raised
    immediately.

    With a render_spec: always downloads real frames (frame-accurate section,
    never stream copy) and produces a 1080x1920 vertical render, optionally
    with burned-in captions.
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

    if render_spec is not None:
        return _extract_vertical(
            source_url, start_seconds, end_seconds, output_dir, timeout, render_spec
        )

    try:
        return _extract_copy(source_url, start_seconds, end_seconds, output_dir, timeout)
    except _CopyPathUnsuitable as exc:
        logger.info("Copy path unsuitable (%s); re-encoding", exc)
    except ClipExtractionError as exc:
        if not exc.retryable:
            raise
        logger.warning("Copy path failed (%s); retrying once with re-encode", exc)
    return _extract_reencode(source_url, start_seconds, end_seconds, output_dir, timeout)


def _extract_copy(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
) -> ExtractionResult:
    requested = end_seconds - start_seconds
    # Pad the end so the GOP-shifted window still contains the requested end;
    # the padding stays in the delivered clip (see module docstring).
    section = f"*{start_seconds:.3f}-{end_seconds + SECTION_END_PAD:.3f}"
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "--download-sections", section,
        "-f", COPY_FORMAT,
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
    if not (
        set(info.video_codecs) <= MP4_SAFE_VIDEO_CODECS
        and set(info.audio_codecs) <= MP4_SAFE_AUDIO_CODECS
    ):
        raise _CopyPathUnsuitable(
            f"codecs video={info.video_codecs} audio={info.audio_codecs}"
        )
    output = _remux_faststart(downloaded, output_dir / "clip.mp4")
    _validate_output(
        output,
        requested,
        under_tolerance=GOP_TOLERANCE_SECONDS,
        over_tolerance=SECTION_END_PAD + GOP_TOLERANCE_SECONDS,
    )
    return ExtractionResult(
        output=output,
        mode="copy",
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


def _extract_vertical(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int,
    spec: RenderSpec,
) -> ExtractionResult:
    """Vertical 1080x1920 render: frame download -> captions -> one encode."""
    requested = end_seconds - start_seconds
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

    output = output_dir / "clip.mp4"
    cmd = render.build_render_command(
        source, output, spec, info.width, info.height, ass_path
    )
    logger.info(
        "Rendering vertical clip: layout=%s captions=%s source=%dx%d",
        spec.layout.value, spec.captions.enabled, info.width, info.height,
    )
    try:
        returncode, _, stderr = _run_process(
            cmd, timeout=render.RENDER_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Vertical render timed out", retryable=True) from exc
    if returncode != 0 or not output.exists():
        tail = "\n".join(stderr.strip().splitlines()[-5:])
        raise ClipExtractionError(
            "Vertical render failed", retryable=True, stderr_tail=tail
        )
    _validate_output(
        output,
        requested,
        under_tolerance=DURATION_TOLERANCE_SECONDS,
        over_tolerance=DURATION_TOLERANCE_SECONDS,
    )
    return ExtractionResult(
        output=output,
        mode="vertical",
        download_seconds=download_seconds,
        process_seconds=time.monotonic() - process_started,
        output_bytes=output.stat().st_size,
        transcribed=transcribed,
        transcribe_seconds=transcribe_seconds,
    )


def _remux_faststart(source: Path, target: Path) -> Path:
    """Remux the copied section as-is with faststart for progressive playback.

    We deliberately do NOT trim the section to the requested duration: the
    copied download starts at the keyframe at-or-before the requested start
    (a shift of 0..1 GOP), so cutting the first `requested` seconds would
    drop up to a GOP of the requested ENDING — usually the payoff of the
    clip. Instead the delivered clip keeps the full padded window: it always
    contains the entire requested range, at the cost of starting up to one
    GOP early and running up to SECTION_END_PAD long. Frame-accurate cuts
    remain the re-encode path's job.
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-i", str(source),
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
