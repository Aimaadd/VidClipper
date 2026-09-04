from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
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

# One hourly window for clip creation, keyed per user AND per IP. Clip
# creation requires sign-in, but sign-up is cheap — without the IP key, one
# address could mint accounts to multiply its quota. Per-process state — see
# app/ratelimit.py.
_clip_limiter = SlidingWindowLimiter(window_seconds=3600)


def _clip_create_rate_limit(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    settings = get_settings()
    retry_after = _clip_limiter.check(
        f"clips:user:{user.id}", settings.rate_limit_authed_clips_per_hour
    )
    if retry_after is None:
        retry_after = _clip_limiter.check(
            f"clips:ip:{client_ip(request)}", settings.rate_limit_clips_per_hour_per_ip
        )
    if retry_after is not None:
        raise rate_limited(retry_after)


def _as_utc(value: datetime) -> datetime:
    # SQLite (tests) returns naive datetimes; treat them as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _is_expired_at(
    status: ClipStatus, completed_at: datetime | None, updated_at: datetime
) -> bool:
    """The S3 lifecycle rule deletes objects after clip_retention_days; the DB
    is never told, so expiry is derived from the completion timestamp.
    completed_at is authoritative (updated_at moves on any later row touch,
    which would wrongly revive a URL to a deleted object)."""
    if status != ClipStatus.completed:
        return False
    completed = completed_at or updated_at
    retention = timedelta(days=get_settings().clip_retention_days)
    return utcnow() - _as_utc(completed) > retention


def _is_expired(clip: ClipJob) -> bool:
    return _is_expired_at(clip.status, clip.completed_at, clip.updated_at)


# Poll-visible state only: the ETag must change exactly when the poll response
# body would (P2-4). The expired bit is included because expiry flips the body
# (clip_url nulled) without any row write moving updated_at.
def _poll_etag(
    status: ClipStatus,
    phase: str | None,
    updated_at: datetime,
    s3_key: str | None,
    expired: bool,
) -> str:
    stamp = _as_utc(updated_at).timestamp()
    return f'W/"{status.value}:{phase}:{stamp}:{s3_key}:{int(expired)}"'


def _if_none_match_hit(header: str | None, etag: str) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    return etag in (candidate.strip() for candidate in header.split(","))


# Columns needed to authorize a poll and compute its ETag — loaded first so a
# matching If-None-Match returns 304 without touching the video join or
# serialization (the 95% case on the 2s status poll).
_POLL_COLUMNS = (
    ClipJob.user_id,
    ClipJob.status,
    ClipJob.phase,
    ClipJob.updated_at,
    ClipJob.s3_key,
    ClipJob.completed_at,
)


def _to_out(clip: ClipJob) -> ClipOut:
    out = ClipOut.model_validate(clip)
    if _is_expired(clip):
        out.expired = True
        out.clip_url = None
        out.thumbnail_url = None
    else:
        out.clip_url = clip_public_url(clip.s3_key)
        out.thumbnail_url = clip_public_url(clip.thumb_s3_key)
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
    user: User = Depends(get_current_user),
) -> ClipOut:
    settings = get_settings()

    # Clip creation requires sign-in (get_current_user 401s otherwise). Cap
    # each user's concurrent jobs.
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
        user_id=user.id,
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
def get_shared_clip(
    slug: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ClipOut:
    row = db.execute(select(*_POLL_COLUMNS).where(ClipJob.share_slug == slug)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    etag = _poll_etag(
        row.status,
        row.phase,
        row.updated_at,
        row.s3_key,
        _is_expired_at(row.status, row.completed_at, row.updated_at),
    )
    if _if_none_match_hit(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={"ETag": etag})

    clip = db.scalar(
        select(ClipJob).options(joinedload(ClipJob.video)).where(ClipJob.share_slug == slug)
    )
    out = _to_out(clip)
    # Failure detail (even sanitized) is for the creator; the public share
    # audience only learns that the clip does not exist in a usable form.
    if out.error is not None:
        out.error = "This clip could not be created"
    response.headers["ETag"] = _poll_etag(
        clip.status, clip.phase, clip.updated_at, clip.s3_key, out.expired
    )
    return out


@router.get("/{clip_id}", response_model=ClipOut)
def get_clip(
    clip_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user_optional),
) -> ClipOut:
    row = db.execute(select(*_POLL_COLUMNS).where(ClipJob.id == clip_id)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    # Owned clips are visible only to their owner; 404 (not 403) so outsiders
    # cannot confirm a clip id exists. Anonymous clips stay pollable by UUID —
    # their creator has no credentials to present. Authorization runs BEFORE
    # the conditional-GET shortcut: a matching ETag must never confirm a
    # foreign clip id via a 304.
    if row.user_id is not None and (user is None or user.id != row.user_id):
        raise HTTPException(status_code=404, detail="Clip not found")
    etag = _poll_etag(
        row.status,
        row.phase,
        row.updated_at,
        row.s3_key,
        _is_expired_at(row.status, row.completed_at, row.updated_at),
    )
    if _if_none_match_hit(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers={"ETag": etag})

    clip = db.scalar(
        select(ClipJob).options(joinedload(ClipJob.video)).where(ClipJob.id == clip_id)
    )
    out = _to_out(clip)
    # Recomputed from the fully loaded row so the header always matches the
    # body even if the job advanced between the two queries.
    response.headers["ETag"] = _poll_etag(
        clip.status, clip.phase, clip.updated_at, clip.s3_key, out.expired
    )
    return out
