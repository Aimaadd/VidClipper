from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator

from app.models import ClipStatus, Platform, PublishTarget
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
    # Same file served as an attachment (the Download button).
    download_url: str | None = None
    # Poster frame for the finished clip (None until generated / after expiry).
    thumbnail_url: str | None = None
    # Coarse progress while processing: downloading|rendering.
    phase: str | None = None
    # True once the retention sweep deleted the files; URLs are None.
    expired: bool = False
    render_spec: RenderSpec | None = None
    created_at: datetime
    video: VideoOut

    model_config = {"from_attributes": True}


# ---- Publishing / connections ----


class ConnectionOut(BaseModel):
    """One publish target's connection state on this instance."""

    target: PublishTarget
    # The owner registered an OAuth app for this target (credentials set).
    configured: bool
    # Callback URL to register in the platform's OAuth app settings.
    redirect_uri: str
    connected: bool
    # Connected AND the granted scope covers publishing. A connection made
    # while declining the upload permission needs a reconnect.
    can_publish: bool
    username: str | None = None


class PublishTargetIn(BaseModel):
    target: PublishTarget
    title: str | None = Field(default=None, max_length=200)
    caption: str | None = Field(default=None, max_length=2200)
    # Platform visibility. TikTok requires one of its creator_info options;
    # others map "public"/"private". Defaults are applied server-side.
    privacy: str | None = Field(default=None, max_length=32)


class PublishCreateRequest(BaseModel):
    targets: list[PublishTargetIn] = Field(min_length=1, max_length=4)
    # Post at this time instead of right away. Must carry a UTC offset so
    # the browser's local time is unambiguous.
    scheduled_at: datetime | None = None

    @field_validator("scheduled_at")
    @classmethod
    def _require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("scheduled_at needs a timezone offset")
        return value.astimezone(timezone.utc)


class PublishJobOut(BaseModel):
    id: str
    clip_id: str
    target: PublishTarget
    status: ClipStatus
    external_url: str | None = None
    error: str | None = None
    scheduled_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ScheduledClipOut(BaseModel):
    id: str
    share_slug: str
    title: str | None
    thumbnail_url: str | None


class ScheduledPublishOut(PublishJobOut):
    """An upcoming scheduled post, with enough of its clip to list it."""

    clip: ScheduledClipOut
