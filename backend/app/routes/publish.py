"""Publish finished clips to the connected platforms."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app import storage
from app.db import get_db
from app.models import ClipJob, ClipStatus, PublishJob, PublishTarget, utcnow
from app.routes.clips import _is_expired
from app.schemas import (
    PublishCreateRequest,
    PublishJobOut,
    ScheduledClipOut,
    ScheduledPublishOut,
)

router = APIRouter(prefix="/api", tags=["publish"])

# Default visibility when the client doesn't specify one. TikTok's only
# always-safe default (unaudited apps) is SELF_ONLY; the client should present
# the creator_info options and override this.
_DEFAULT_PRIVACY = {
    PublishTarget.youtube: "private",
    PublishTarget.tiktok: "SELF_ONLY",
    PublishTarget.x: "public",
    PublishTarget.instagram: "public",
}


@router.post(
    "/clips/{clip_id}/publish", response_model=list[PublishJobOut], status_code=201
)
def publish_clip(
    clip_id: str,
    body: PublishCreateRequest,
    db: Session = Depends(get_db),
) -> list[PublishJobOut]:
    clip = db.get(ClipJob, clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    if clip.status != ClipStatus.completed or _is_expired(clip):
        raise HTTPException(status_code=409, detail="Clip is not available to publish")

    targets = [t.target for t in body.targets]
    if len(set(targets)) != len(targets):
        raise HTTPException(status_code=422, detail="Duplicate target in request")
    if body.scheduled_at is not None and body.scheduled_at <= utcnow():
        raise HTTPException(status_code=422, detail="Pick a time in the future")

    # Each committed `queued` row is a queue entry the worker polls for; a
    # scheduled one only becomes runnable at available_at.
    jobs: list[PublishJob] = []
    for t in body.targets:
        job = PublishJob(
            clip_id=clip.id,
            target=t.target,
            title=t.title,
            caption=t.caption,
            privacy=t.privacy or _DEFAULT_PRIVACY[t.target],
            scheduled_at=body.scheduled_at,
            available_at=body.scheduled_at,
        )
        db.add(job)
        jobs.append(job)
    db.commit()

    for job in jobs:
        db.refresh(job)
    return [PublishJobOut.model_validate(j) for j in jobs]


@router.get("/clips/{clip_id}/publishes", response_model=list[PublishJobOut])
def list_clip_publishes(clip_id: str, db: Session = Depends(get_db)) -> list[PublishJobOut]:
    if db.get(ClipJob, clip_id) is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    jobs = db.scalars(
        select(PublishJob)
        .where(PublishJob.clip_id == clip_id)
        .order_by(PublishJob.created_at.desc())
    ).all()
    return [PublishJobOut.model_validate(j) for j in jobs]


@router.get("/publishes/scheduled", response_model=list[ScheduledPublishOut])
def list_scheduled(db: Session = Depends(get_db)) -> list[ScheduledPublishOut]:
    """Scheduled posts that haven't gone out yet, soonest first."""
    jobs = db.scalars(
        select(PublishJob)
        .options(joinedload(PublishJob.clip).joinedload(ClipJob.video))
        .where(
            PublishJob.status == ClipStatus.queued,
            PublishJob.scheduled_at.is_not(None),
        )
        .order_by(PublishJob.scheduled_at)
    ).all()
    return [
        ScheduledPublishOut(
            **PublishJobOut.model_validate(job).model_dump(),
            clip=ScheduledClipOut(
                id=job.clip.id,
                share_slug=job.clip.share_slug,
                title=job.clip.video.title,
                thumbnail_url=storage.media_url(job.clip.thumb_key),
            ),
        )
        for job in jobs
    ]


@router.post("/publishes/{publish_job_id}/cancel", response_model=PublishJobOut)
def cancel_publish(publish_job_id: str, db: Session = Depends(get_db)) -> PublishJobOut:
    """Withdraw a post that hasn't started. The row lock keeps the worker
    from claiming it mid-cancel; once it is processing it can't be stopped."""
    job = db.scalar(
        select(PublishJob).where(PublishJob.id == publish_job_id).with_for_update()
    )
    if job is None:
        raise HTTPException(status_code=404, detail="Publish job not found")
    if job.status == ClipStatus.canceled:
        return PublishJobOut.model_validate(job)
    if job.status != ClipStatus.queued:
        raise HTTPException(status_code=409, detail="This post has already started")
    job.status = ClipStatus.canceled
    job.available_at = None
    job.completed_at = utcnow()
    db.commit()
    db.refresh(job)
    return PublishJobOut.model_validate(job)
