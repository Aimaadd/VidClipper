from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app import storage
from app.config import get_settings
from app.db import get_db
from app.models import ClipJob, ClipStatus, Video, utcnow
from app.schemas import ClipCreateRequest, ClipOut

router = APIRouter(prefix="/api/clips", tags=["clips"])


def _as_utc(value: datetime) -> datetime:
    # SQLite (tests) returns naive datetimes; treat them as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _is_expired_at(
    status: ClipStatus, completed_at: datetime | None, updated_at: datetime
) -> bool:
    """Past clip_retention_days the worker sweep deletes the files, so
    expiry is derived from the completion timestamp (0 days = keep forever).
    completed_at is authoritative: updated_at moves on any later row touch."""
    retention_days = get_settings().clip_retention_days
    if status != ClipStatus.completed or retention_days <= 0:
        return False
    completed = completed_at or updated_at
    return utcnow() - _as_utc(completed) > timedelta(days=retention_days)


def _is_expired(clip: ClipJob) -> bool:
    return _is_expired_at(clip.status, clip.completed_at, clip.updated_at)


# Poll-visible state only: the ETag must change exactly when the poll response
# body would (P2-4). The expired bit is included because expiry flips the body
# (clip_url nulled) without any row write moving updated_at.
def _poll_etag(
    status: ClipStatus,
    phase: str | None,
    updated_at: datetime,
    media_key: str | None,
    expired: bool,
) -> str:
    stamp = _as_utc(updated_at).timestamp()
    return f'W/"{status.value}:{phase}:{stamp}:{media_key}:{int(expired)}"'


def _if_none_match_hit(header: str | None, etag: str) -> bool:
    if not header:
        return False
    if header.strip() == "*":
        return True
    return etag in (candidate.strip() for candidate in header.split(","))


# Columns needed to compute a poll's ETag — loaded first so a matching
# If-None-Match returns 304 without touching the video join or
# serialization (the 95% case on the 2s status poll).
_POLL_COLUMNS = (
    ClipJob.status,
    ClipJob.phase,
    ClipJob.updated_at,
    ClipJob.media_key,
    ClipJob.completed_at,
)


def _to_out(clip: ClipJob) -> ClipOut:
    out = ClipOut.model_validate(clip)
    if _is_expired(clip):
        out.expired = True
        out.clip_url = None
        out.thumbnail_url = None
    else:
        out.clip_url = storage.media_url(clip.media_key)
        out.download_url = storage.media_url(clip.media_key, download=True)
        out.thumbnail_url = storage.media_url(clip.thumb_key)
    return out


@router.post("", response_model=ClipOut, status_code=201)
def create_clip(body: ClipCreateRequest, db: Session = Depends(get_db)) -> ClipOut:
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

    # render_spec structure (layout enum, per-layout required regions, region
    # bounds) is fully validated by the pydantic model; a null spec keeps the
    # original 16:9 stream-copy path. The committed `queued` row is the queue
    # entry the worker polls for.
    clip = ClipJob(
        video_id=video.id,
        start_seconds=body.start_seconds,
        end_seconds=body.end_seconds,
        render_spec=body.render_spec.model_dump(mode="json") if body.render_spec else None,
    )
    db.add(clip)
    db.commit()
    db.refresh(clip)
    return _to_out(clip)


_MAX_BATCH_IDS = 100


@router.get("", response_model=list[ClipOut])
def get_clips(
    ids: str = Query(..., max_length=_MAX_BATCH_IDS * 37),
    db: Session = Depends(get_db),
) -> list[ClipOut]:
    """Batch read for the browser-stored history: comma-separated clip ids,
    newest first. Unknown ids are skipped (history may outlive clips)."""
    wanted = [i for i in dict.fromkeys(p.strip() for p in ids.split(",")) if i]
    if len(wanted) > _MAX_BATCH_IDS:
        raise HTTPException(status_code=422, detail=f"At most {_MAX_BATCH_IDS} ids")
    clips = db.scalars(
        select(ClipJob)
        .options(joinedload(ClipJob.video))
        .where(ClipJob.id.in_(wanted))
        .order_by(ClipJob.created_at.desc())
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
        row.media_key,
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
        clip.status, clip.phase, clip.updated_at, clip.media_key, out.expired
    )
    return out


@router.get("/{clip_id}", response_model=ClipOut)
def get_clip(
    clip_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ClipOut:
    # Clip ids are random UUIDs, so the id itself is the capability to read
    # the clip (and its sanitized error); the public audience uses the share
    # slug, which hides failure detail.
    row = db.execute(select(*_POLL_COLUMNS).where(ClipJob.id == clip_id)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    etag = _poll_etag(
        row.status,
        row.phase,
        row.updated_at,
        row.media_key,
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
        clip.status, clip.phase, clip.updated_at, clip.media_key, out.expired
    )
    return out
