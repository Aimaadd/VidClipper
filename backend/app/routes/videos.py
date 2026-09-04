from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Video, utcnow
from app.ratelimit import rate_limit
from app.schemas import ResolveRequest, VideoOut
from app.ytdlp import (
    FrameGrabError,
    MetadataError,
    ResolverBusyError,
    UnsupportedUrlError,
    fetch_metadata,
    grab_frame,
    parse_video_url,
)

router = APIRouter(prefix="/api/videos", tags=["videos"])

_resolve_rate_limit = rate_limit("resolve", "rate_limit_resolve_per_minute", 60)
# Per-IP: each frame grab spawns yt-dlp + ffmpeg, so it is rate limited
# independently of (and tighter than) plain metadata resolution.
_frame_rate_limit = rate_limit("frame", "frame_grab_rate_per_min", 60)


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

    def apply_metadata(target: Video) -> None:
        target.title = meta.get("title")
        target.duration_seconds = duration
        target.thumbnail_url = meta.get("thumbnail")
        target.channel = meta.get("channel") or meta.get("uploader")
        target.resolved_at = utcnow()

    if video is None or video.source_id != source_id:
        video = db.scalar(
            select(Video).where(Video.platform == platform, Video.source_id == source_id)
        )
    if video is None:
        video = Video(platform=platform, source_id=source_id, source_url=body.url)
        db.add(video)

    apply_metadata(video)
    try:
        db.commit()
    except IntegrityError:
        # A concurrent resolve won the insert race under
        # uq_video_platform_source; adopt its row and update the metadata.
        db.rollback()
        video = db.scalar(
            select(Video).where(Video.platform == platform, Video.source_id == source_id)
        )
        if video is None:  # not the dedup conflict — surface it
            raise
        apply_metadata(video)
        db.commit()
    db.refresh(video)
    return video


@router.get(
    "/{video_id}/frame",
    dependencies=[Depends(_frame_rate_limit)],
    responses={200: {"content": {"image/jpeg": {}}}},
)
def get_video_frame(
    video_id: str,
    t: float = Query(ge=0, allow_inf_nan=False, description="Timestamp in seconds"),
    db: Session = Depends(get_db),
) -> Response:
    """One JPEG frame from the source at ``t``, for the region editor.

    The grab is a partial download of ~0.5s of <=720p video, never the full
    source (see app.ytdlp.grab_frame for the safety posture).
    """
    video = db.get(Video, video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found; resolve the URL first")
    if video.duration_seconds and t > video.duration_seconds:
        raise HTTPException(
            status_code=422, detail="Timestamp is beyond the end of the video"
        )

    try:
        jpeg = grab_frame(video.source_url, t)
    except ResolverBusyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Frame grabber busy, try again shortly",
            headers={"Retry-After": "5"},
        ) from exc
    except FrameGrabError as exc:
        # grab_frame messages are already sanitized (never raw stderr).
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return Response(
        content=jpeg,
        media_type="image/jpeg",
        # Frames are immutable for a given (video, t); a short private cache
        # absorbs scrubbing back and forth without a shared-cache leak.
        headers={"Cache-Control": "private, max-age=300"},
    )
