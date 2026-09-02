from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://vidclipper:vidclipper@localhost:5432/vidclipper"

    # AWS / LocalStack
    aws_region: str = "us-east-1"
    aws_endpoint_url: str | None = None  # set to http://localhost:4566 for LocalStack
    s3_bucket: str = "vidclipper-clips"
    sqs_queue_url: str = "http://localhost:4566/000000000000/vidclipper-jobs"

    # Public base URL for serving finished clips (CloudFront in prod).
    # When empty, the API falls back to presigned S3 URLs.
    clip_cdn_base_url: str | None = None

    # Clerk auth. Auth is optional when unset (local dev).
    clerk_issuer: str | None = None  # e.g. https://your-app.clerk.accounts.dev
    clerk_authorized_parties: str | None = None  # comma-separated origins

    cors_origins: str = "http://localhost:3000"

    # Clip constraints
    max_clip_seconds: int = 300
    max_source_duration_seconds: int = 6 * 60 * 60

    # Mirrors the S3 lifecycle rule (infra/terraform clip_retention_days).
    # Completed clips older than this are reported as expired instead of
    # serving a CDN URL that S3 has already deleted.
    clip_retention_days: int = 30

    # Rate limiting / abuse controls (per-process; see app/ratelimit.py)
    rate_limit_resolve_per_minute: int = 10  # per IP
    rate_limit_anon_clips_per_hour: int = 10  # per IP
    rate_limit_authed_clips_per_hour: int = 60  # per user
    max_active_clip_jobs_per_user: int = 3  # queued + processing

    # Resolve hardening
    resolve_cache_ttl_seconds: int = 900  # serve videos.resolved_at rows this fresh without yt-dlp
    ytdlp_metadata_timeout_seconds: int = 10
    ytdlp_metadata_concurrency: int = 4  # max concurrent yt-dlp metadata subprocesses per process

    # DB pool sizing (API process; worker configures its own engine)
    db_pool_size: int = 5
    db_max_overflow: int = 5


@lru_cache
def get_settings() -> Settings:
    return Settings()
