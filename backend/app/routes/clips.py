from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.aws import clip_public_url, enqueue_clip_job
from app.auth import get_current_user, get_current_user_optional
from app.config import get_settings
from app.db import get_db
from app.models import ClipJob, ClipStatus, User, Video, utcnow
from app.ratelimit import SlidingWindowLimiter, client_ip, rate_limited
from app.schemas import ClipCreateRequest, ClipOut

router = APIRouter(prefix="/api/clips", tags=["clips"])

# One hourly window for clip creation; keys distinguish authed users from
# anonymous IPs. Per-process state — see app/ratelimit.py.
_clip_limiter = SlidingWindowLimiter(window_seconds=3600)


def _clip_create_rate_limit(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    settings = get_settings()
    if user is not None:
        key = f"clips:user:{user.id}"
        limit = settings.rate_limit_authed_clips_per_hour
    else:
        key = f"clips:ip:{client_ip(request)}"
        limit = settings.rate_limit_anon_clips_per_hour
    retry_after = _clip_limiter.check(key, limit)
    if retry_after is not None:
        raise rate_limited(retry_after)


def _as_utc(value: datetime) -> datetime:
    # SQLite (tests) returns naive datetimes; treat them as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _is_expired(clip: ClipJob) -> bool:
    """The S3 lifecycle rule deletes objects after clip_retention_days; the DB
    is never told, so expiry is derived from the completion timestamp.
    completed_at is authoritative (updated_at moves on any later row touch,
    which would wrongly revive a URL to a deleted object)."""
    if clip.status != ClipStatus.completed:
        return False
    completed = clip.completed_at or clip.updated_at
    retention = timedelta(days=get_settings().clip_retention_days)
    return utcnow() - _as_utc(completed) > retention


def _to_out(clip: ClipJob) -> ClipOut:
    out = ClipOut.model_validate(clip)
    if _is_expired(clip):
        out.expired = True
        out.clip_url = None
    else:
        out.clip_url = clip_public_url(clip.s3_key)
    return out


@router.post(
    "",
    response_model=ClipOut,
    status_code=201,
    dependencies=[Depends(_clip_create_rate_limit)],
)
def create_clip(
    body: ClipCreateRequest,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user_optional),
) -> ClipOut:
    settings = get_settings()

    # Concurrent-jobs cap for authenticated users. Anonymous jobs have no
    # stable identity, so the per-IP hourly limiter above is their only cap.
    if user is not None:
        active = db.scalar(
            select(func.count())
            .select_from(ClipJob)
            .where(
                ClipJob.user_id == user.id,
                ClipJob.status.in_([ClipStatus.queued, ClipStatus.processing]),
            )
        )
        if active >= settings.max_active_clip_jobs_per_user:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"You already have {active} clips in progress; "
                    "wait for one to finish"
                ),
                headers={"Retry-After": "30"},
            )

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

    # render_spec structure (layout enum, per-layout required regions, region
    # bounds) is fully validated by the pydantic model; a null spec keeps the
    # original 16:9 stream-copy path. Vertical/caption jobs re-encode and are
    # markedly heavier than stream copy — a future per-plan gate for
    # render_spec jobs belongs right here, next to the concurrency cap.
    clip = ClipJob(
        video_id=video.id,
        user_id=user.id if user else None,
        start_seconds=body.start_seconds,
        end_seconds=body.end_seconds,
        render_spec=body.render_spec.model_dump(mode="json") if body.render_spec else None,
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
    out = _to_out(clip)
    # Failure detail (even sanitized) is for the creator; the public share
    # audience only learns that the clip does not exist in a usable form.
    if out.error is not None:
        out.error = "This clip could not be created"
    return out


@router.get("/{clip_id}", response_model=ClipOut)
def get_clip(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user_optional),
) -> ClipOut:
    clip = db.scalar(
        select(ClipJob).options(joinedload(ClipJob.video)).where(ClipJob.id == clip_id)
    )
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    # Owned clips are visible only to their owner; 404 (not 403) so outsiders
    # cannot confirm a clip id exists. Anonymous clips stay pollable by UUID —
    # their creator has no credentials to present.
    if clip.user_id is not None and (user is None or user.id != clip.user_id):
        raise HTTPException(status_code=404, detail="Clip not found")
    return _to_out(clip)
