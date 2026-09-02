"""Extract a section of a remote video without downloading the whole file.

yt-dlp's --download-sections fetches only the HLS/DASH segments covering
the requested range; --force-keyframes-at-cuts re-encodes at the cut
points (via ffmpeg) so clips start and end frame-accurately.
"""

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# Passed to yt-dlp's internal ffmpeg invocation (output args). veryfast keeps
# re-encode latency reasonable on Fargate CPUs; +faststart moves the moov atom
# to the front so clips are streamable before full download.
FFMPEG_OUTPUT_ARGS = "ffmpeg_o:-preset veryfast -movflags +faststart"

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


def extract_clip(
    source_url: str,
    start_seconds: float,
    end_seconds: float,
    output_dir: Path,
    timeout: int = 600,
) -> Path:
    """Download only [start, end] of the source video and return the MP4 path."""
    output_template = str(output_dir / "clip.%(ext)s")
    section = f"*{start_seconds:.3f}-{end_seconds:.3f}"
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "--download-sections", section,
        "--force-keyframes-at-cuts",
        # Cap at 1080p to keep clips small and jobs fast.
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--merge-output-format", "mp4",
        "--remux-video", "mp4",
        "--downloader-args", FFMPEG_OUTPUT_ARGS,
        "-o", output_template,
        source_url,
    ]
    logger.info("Running: %s", " ".join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Clip extraction timed out", retryable=True) from exc

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        tail = "\n".join(stderr.splitlines()[-5:])
        retryable, reason = classify_extraction_error(stderr)
        logger.error("yt-dlp failed (retryable=%s): %s\nstderr tail:\n%s", retryable, reason, tail)
        raise ClipExtractionError(reason, retryable=retryable, stderr_tail=tail)

    output = output_dir / "clip.mp4"
    if not output.exists():
        candidates = list(output_dir.glob("clip.*"))
        if not candidates:
            raise ClipExtractionError("yt-dlp produced no output file")
        output = _remux_to_mp4(candidates[0])
    return output


def _remux_to_mp4(source: Path) -> Path:
    target = source.with_suffix(".mp4")
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(source), "-c", "copy", "-movflags", "+faststart", str(target)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0 or not target.exists():
        raise ClipExtractionError("Failed to remux clip to MP4")
    return target
