from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Video, utcnow
from app.ratelimit import rate_limit
from app.schemas import ResolveRequest, VideoOut
from app.ytdlp import (
    MetadataError,
    ResolverBusyError,
    UnsupportedUrlError,
    fetch_metadata,
    parse_video_url,
)

router = APIRouter(prefix="/api/videos", tags=["videos"])

_resolve_rate_limit = rate_limit("resolve", "rate_limit_resolve_per_minute", 60)


def _as_utc(value: datetime) -> datetime:
    # SQLite (tests) returns naive datetimes; treat them as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


@router.post("/resolve", response_model=VideoOut, dependencies=[Depends(_resolve_rate_limit)])
def resolve_video(body: ResolveRequest, db: Session = Depends(get_db)) -> Video:
    try:
        platform, url_video_id = parse_video_url(body.url)
    except UnsupportedUrlError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    settings = get_settings()

    # Cache: the strict URL regexes capture the video id, which matches
    # Video.source_id for YouTube/Twitch (and usually Kick). A fresh row is
    # served without spawning yt-dlp; a hint miss just falls through.
    video = db.scalar(
        select(Video).where(Video.platform == platform, Video.source_id == url_video_id)
    )
    if video is not None and video.resolved_at is not None:
        ttl = timedelta(seconds=settings.resolve_cache_ttl_seconds)
        if utcnow() - _as_utc(video.resolved_at) < ttl:
            return video

    try:
        meta = fetch_metadata(body.url)
    except ResolverBusyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Resolver busy, try again shortly",
            headers={"Retry-After": "5"},
        ) from exc
    except MetadataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    source_id = str(meta.get("id") or "")
    if not source_id:
        raise HTTPException(status_code=422, detail="Could not identify this video")

    duration = meta.get("duration")
    if meta.get("is_live"):
        raise HTTPException(status_code=422, detail="Live streams are not supported yet")
    if duration and duration > settings.max_source_duration_seconds:
        raise HTTPException(status_code=422, detail="Video is too long to clip")

    if video is None or video.source_id != source_id:
        video = db.scalar(
            select(Video).where(Video.platform == platform, Video.source_id == source_id)
        )
    if video is None:
        video = Video(platform=platform, source_id=source_id, source_url=body.url)
        db.add(video)

    video.title = meta.get("title")
    video.duration_seconds = duration
    video.thumbnail_url = meta.get("thumbnail")
    video.channel = meta.get("channel") or meta.get("uploader")
    video.resolved_at = utcnow()
    db.commit()
    db.refresh(video)
    return video
