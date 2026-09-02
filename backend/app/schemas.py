from datetime import datetime

from pydantic import BaseModel, Field

from app.models import ClipStatus, Platform
from app.rendering import RenderSpec


class ResolveRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


class VideoOut(BaseModel):
    id: str
    platform: Platform
    source_url: str
    source_id: str
    title: str | None
    duration_seconds: float | None
    thumbnail_url: str | None
    channel: str | None

    model_config = {"from_attributes": True}


class ClipCreateRequest(BaseModel):
    video_id: str
    # allow_inf_nan=False: inf inputs make end-start NaN, which fails OPEN
    # through the max-duration comparison guards.
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(gt=0, allow_inf_nan=False)
    # Null => original 16:9 clip; present => vertical 9:16 re-encode.
    render_spec: RenderSpec | None = None


class ClipOut(BaseModel):
    id: str
    share_slug: str
    status: ClipStatus
    start_seconds: float
    end_seconds: float
    error: str | None
    clip_url: str | None = None
    # True when the clip outlived the S3 retention window; clip_url is None.
    expired: bool = False
    render_spec: RenderSpec | None = None
    created_at: datetime
    video: VideoOut

    model_config = {"from_attributes": True}
