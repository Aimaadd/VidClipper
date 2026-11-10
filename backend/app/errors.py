"""User-facing sanitization of yt-dlp failures (P1-6).

Maps raw yt-dlp stderr to a small set of clean messages safe to return from
the API. Raw stderr must only ever go to logs. The marker table mirrors the
classification in backend/worker/clipper.py; app code must not import from
the worker package, so the mapping is duplicated here deliberately.
"""

# Matched case-insensitively against yt-dlp stderr, first match wins.
_YTDLP_ERROR_MARKERS: tuple[tuple[str, str], ...] = (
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
    ("available in your country", "Video is not available in this region"),
    ("blocked it in your country", "Video is not available in this region"),
    ("geo restriction", "Video is not available in this region"),
    ("geo-restricted", "Video is not available in this region"),
    ("unsupported url", "Unsupported video URL"),
    ("is not a valid url", "Unsupported video URL"),
    ("does not exist", "Video does not exist"),
)

GENERIC_METADATA_ERROR = "Could not fetch video metadata"


def sanitize_ytdlp_error(stderr: str) -> str:
    """Return a clean, user-facing message for a yt-dlp failure."""
    lowered = stderr.lower()
    for marker, reason in _YTDLP_ERROR_MARKERS:
        if marker in lowered:
            return reason
    return GENERIC_METADATA_ERROR
