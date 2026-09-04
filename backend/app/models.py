import enum
import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Enum, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


def new_slug() -> str:
    # 96 bits: share slugs are public capability URLs, so make brute force
    # infeasible even against an un-rate-limited endpoint. 16 chars fits the
    # String(16) column exactly.
    return secrets.token_urlsafe(12)


class Base(DeclarativeBase):
    pass


class Platform(str, enum.Enum):
    youtube = "youtube"
    twitch = "twitch"
    kick = "kick"


class ClipStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class PublishTarget(str, enum.Enum):
    youtube = "youtube"
    tiktok = "tiktok"
    x = "x"
    instagram = "instagram"


# Which Better Auth provider (account.providerId) backs each publish target's
# token. Instagram is not a Better Auth provider (see platform_connections).
# YouTube uploads use the Google connection's youtube.upload scope; X is the
# "twitter" provider in Better Auth.
AUTH_PROVIDER_FOR_TARGET: dict[PublishTarget, str] = {
    PublishTarget.youtube: "google",
    PublishTarget.tiktok: "tiktok",
    PublishTarget.x: "twitter",
}


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    # Better Auth user id (JWT `sub`). One VidClipper account per auth user.
    auth_user_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    clips: Mapped[list["ClipJob"]] = relationship(back_populates="user")


class Video(Base):
    __tablename__ = "videos"
    # One row per source video: concurrent resolves upsert instead of
    # inserting duplicates (P2-5).
    __table_args__ = (
        UniqueConstraint("platform", "source_id", name="uq_video_platform_source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    platform: Mapped[Platform] = mapped_column(Enum(Platform, native_enum=False, length=16))
    source_url: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    channel: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Last successful yt-dlp metadata fetch; rows fresher than the resolve
    # cache TTL are served without re-running yt-dlp.
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    clips: Mapped[list["ClipJob"]] = relationship(back_populates="video")


class ClipJob(Base):
    __tablename__ = "clip_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    share_slug: Mapped[str] = mapped_column(String(16), unique=True, index=True, default=new_slug)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id"), index=True)
    start_seconds: Mapped[float] = mapped_column(Float)
    end_seconds: Mapped[float] = mapped_column(Float)
    status: Mapped[ClipStatus] = mapped_column(
        Enum(ClipStatus, native_enum=False, length=16), default=ClipStatus.queued, index=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    s3_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Clip poster frame in S3 (clips/{id}.jpg), set by the worker (P2-7).
    thumb_s3_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Coarse progress while status=processing: downloading|rendering|uploading
    # (P2-8). Cleared on terminal states.
    phase: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Vertical/caption render config (app.rendering.RenderSpec as JSON).
    # Null => original 16:9 passthrough (stream-copy path).
    render_spec: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Phase timestamps for SLO measurement (queue wait, processing time).
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User | None] = relationship(back_populates="clips")
    video: Mapped[Video] = relationship(back_populates="clips")


class PublishJob(Base):
    """A request to publish one finished clip to one external platform."""

    __tablename__ = "publish_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    clip_id: Mapped[str] = mapped_column(ForeignKey("clip_jobs.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    target: Mapped[PublishTarget] = mapped_column(
        Enum(PublishTarget, native_enum=False, length=16)
    )
    status: Mapped[ClipStatus] = mapped_column(
        Enum(ClipStatus, native_enum=False, length=16), default=ClipStatus.queued, index=True
    )
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    # TikTok compliance requires the creator to pick a privacy level; other
    # targets map it to their own visibility ("public"/"private"/...).
    privacy: Mapped[str | None] = mapped_column(String(32), nullable=True)
    external_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    clip: Mapped[ClipJob] = relationship()
    user: Mapped[User] = relationship()


class PlatformConnection(Base):
    """A first-party OAuth connection Better Auth does not manage (Instagram).

    Better Auth-managed providers (Google/Twitch/TikTok/X) live in its own
    `account` table and are read via app.connections, not stored here.
    """

    __tablename__ = "platform_connections"
    __table_args__ = (UniqueConstraint("user_id", "platform", name="uq_connection_user_platform"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    platform: Mapped[str] = mapped_column(String(32))
    access_token: Mapped[str] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    external_account_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_username: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship()
