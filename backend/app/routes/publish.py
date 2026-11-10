"""Publish finished clips to the connected platforms."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ClipJob, ClipStatus, PublishJob, PublishTarget
from app.routes.clips import _is_expired
from app.schemas import PublishCreateRequest, PublishJobOut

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

    # Each committed `queued` row is a queue entry the worker polls for.
    jobs: list[PublishJob] = []
    for t in body.targets:
        job = PublishJob(
            clip_id=clip.id,
            target=t.target,
            title=t.title,
            caption=t.caption,
            privacy=t.privacy or _DEFAULT_PRIVACY[t.target],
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
