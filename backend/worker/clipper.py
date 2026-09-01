"""Extract a section of a remote video without downloading the whole file.

yt-dlp's --download-sections fetches only the HLS/DASH segments covering
the requested range; --force-keyframes-at-cuts re-encodes at the cut
points (via ffmpeg) so clips start and end frame-accurately.
"""

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


class ClipExtractionError(RuntimeError):
    pass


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
        "-o", output_template,
        source_url,
    ]
    logger.info("Running: %s", " ".join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ClipExtractionError("Clip extraction timed out") from exc

    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-5:])
        raise ClipExtractionError(f"yt-dlp failed:\n{tail}")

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
