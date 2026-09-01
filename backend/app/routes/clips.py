from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.aws import clip_public_url, enqueue_clip_job
from app.auth import get_current_user, get_current_user_optional
from app.config import get_settings
from app.db import get_db
from app.models import ClipJob, User, Video
from app.schemas import ClipCreateRequest, ClipOut

router = APIRouter(prefix="/api/clips", tags=["clips"])


def _to_out(clip: ClipJob) -> ClipOut:
    out = ClipOut.model_validate(clip)
    out.clip_url = clip_public_url(clip.s3_key)
    return out


@router.post("", response_model=ClipOut, status_code=201)
def create_clip(
    body: ClipCreateRequest,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user_optional),
) -> ClipOut:
    settings = get_settings()
    video = db.get(Video, body.video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found; resolve the URL first")

    duration = body.end_seconds - body.start_seconds
    if duration <= 0:
        raise HTTPException(status_code=422, detail="End must be after start")
    if duration > settings.max_clip_seconds:
        raise HTTPException(
            status_code=422,
            detail=f"Clips are limited to {settings.max_clip_seconds} seconds",
        )
    if video.duration_seconds and body.end_seconds > video.duration_seconds + 1:
        raise HTTPException(status_code=422, detail="Clip range is beyond the end of the video")

    clip = ClipJob(
        video_id=video.id,
        user_id=user.id if user else None,
        start_seconds=body.start_seconds,
        end_seconds=body.end_seconds,
    )
    db.add(clip)
    db.commit()

    enqueue_clip_job(clip.id)
    db.refresh(clip)
    return _to_out(clip)


@router.get("/mine", response_model=list[ClipOut])
def list_my_clips(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> list[ClipOut]:
    clips = db.scalars(
        select(ClipJob)
        .options(joinedload(ClipJob.video))
        .where(ClipJob.user_id == user.id)
        .order_by(ClipJob.created_at.desc())
        .limit(100)
    ).all()
    return [_to_out(c) for c in clips]


@router.get("/share/{slug}", response_model=ClipOut)
def get_shared_clip(slug: str, db: Session = Depends(get_db)) -> ClipOut:
    clip = db.scalar(
        select(ClipJob).options(joinedload(ClipJob.video)).where(ClipJob.share_slug == slug)
    )
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    return _to_out(clip)


@router.get("/{clip_id}", response_model=ClipOut)
def get_clip(clip_id: str, db: Session = Depends(get_db)) -> ClipOut:
    clip = db.scalar(
        select(ClipJob).options(joinedload(ClipJob.video)).where(ClipJob.id == clip_id)
    )
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    return _to_out(clip)
