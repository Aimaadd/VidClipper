"""Clip files on local disk, under settings.media_dir.

Keys are relative paths (clips/{job id}.mp4 and clips/{job id}.jpg). Only
keys matching that exact shape resolve to a path, so a key can never point
outside media_dir.
"""

import os
import re
import shutil
from pathlib import Path

from app.config import get_settings

_KEY_RE = re.compile(r"^clips/[0-9a-f-]{36}\.(mp4|jpg)$")

MEDIA_TYPES = {"mp4": "video/mp4", "jpg": "image/jpeg"}


class InvalidKeyError(ValueError):
    pass


def clip_key(clip_job_id: str) -> str:
    return f"clips/{clip_job_id}.mp4"


def thumb_key(clip_job_id: str) -> str:
    return f"clips/{clip_job_id}.jpg"


def path_for(key: str) -> Path:
    if not _KEY_RE.match(key):
        raise InvalidKeyError(key)
    return get_settings().media_dir / key


def save(src: Path, key: str) -> None:
    """Move a finished file into place atomically (readers never see a
    partial file): copy next to the destination, then rename over it."""
    dest = path_for(key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.partial")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


def delete(key: str | None) -> None:
    if key:
        path_for(key).unlink(missing_ok=True)


def media_url(key: str | None, *, download: bool = False) -> str | None:
    if not key:
        return None
    url = f"{get_settings().api_public_url.rstrip('/')}/media/{key}"
    return f"{url}?download=1" if download else url


def public_media_url(key: str | None) -> str | None:
    """URL a platform's servers fetch the clip from (Instagram)."""
    if not key:
        return None
    settings = get_settings()
    base = settings.media_public_url or settings.api_public_url
    return f"{base.rstrip('/')}/media/{key}"
