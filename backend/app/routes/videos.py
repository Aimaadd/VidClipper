from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import Video
from app.schemas import ResolveRequest, VideoOut
from app.ytdlp import MetadataError, UnsupportedUrlError, detect_platform, fetch_metadata

router = APIRouter(prefix="/api/videos", tags=["videos"])


@router.post("/resolve", response_model=VideoOut)
def resolve_video(body: ResolveRequest, db: Session = Depends(get_db)) -> Video:
    try:
        platform = detect_platform(body.url)
    except UnsupportedUrlError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        meta = fetch_metadata(body.url)
    except MetadataError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    source_id = str(meta.get("id") or "")
    if not source_id:
        raise HTTPException(status_code=422, detail="Could not identify this video")

    duration = meta.get("duration")
    if meta.get("is_live"):
        raise HTTPException(status_code=422, detail="Live streams are not supported yet")
    if duration and duration > get_settings().max_source_duration_seconds:
        raise HTTPException(status_code=422, detail="Video is too long to clip")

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
    db.commit()
    db.refresh(video)
    return video
