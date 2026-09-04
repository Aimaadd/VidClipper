import shlex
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

    # Better Auth (runs in the Next.js app; same Postgres). The API verifies
    # its session JWTs via the JWKS it publishes. When better_auth_url is
    # unset, requests without a token are anonymous and any presented token
    # is rejected (local dev without the auth server running).
    better_auth_url: str | None = None  # e.g. https://app.vidclipper.com
    # Optional explicit JWKS URL; defaults to {better_auth_url}/api/auth/jwks.
    better_auth_jwks_url: str | None = None

    def jwks_url(self) -> str | None:
        if self.better_auth_jwks_url:
            return self.better_auth_jwks_url
        if self.better_auth_url:
            return f"{self.better_auth_url.rstrip('/')}/api/auth/jwks"
        return None

    # Publishing
    rate_limit_publish_per_hour: int = 60  # per user, across all targets
    max_active_publish_jobs_per_user: int = 10  # queued + processing

    # OAuth client credentials for refreshing linked-provider tokens. These
    # are the SAME apps Better Auth uses for login/linking; the worker needs
    # them to refresh expired publish tokens. Empty until registered.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    x_client_id: str | None = None
    x_client_secret: str | None = None

    # Instagram (not a Better Auth provider): first-party Business Login flow.
    instagram_app_id: str | None = None
    instagram_app_secret: str | None = None
    # HMAC key for signed OAuth state params (cross-site-safe connect flow).
    # Falls back to instagram_app_secret when unset.
    state_signing_secret: str | None = None
    # Where the IG OAuth callback returns; must match the Meta app config.
    instagram_redirect_uri: str | None = None
    # Where to send the user's browser after connect completes.
    frontend_base_url: str = "http://localhost:3000"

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
    rate_limit_authed_clips_per_hour: int = 60  # per user
    # Secondary per-IP cap: sign-up is cheap, so per-user limits alone let one
    # IP multiply quota by minting accounts. 2x the per-user limit tolerates a
    # couple of legit users behind one NAT while bounding amplification.
    rate_limit_clips_per_hour_per_ip: int = 120
    max_active_clip_jobs_per_user: int = 3  # queued + processing

    # Resolve hardening
    resolve_cache_ttl_seconds: int = 900  # serve videos.resolved_at rows this fresh without yt-dlp
    ytdlp_metadata_timeout_seconds: int = 10
    ytdlp_metadata_concurrency: int = 4  # max concurrent yt-dlp metadata subprocesses per process

    # Preview-frame grabs (region editor). Each grab spawns yt-dlp + ffmpeg,
    # so it gets its own (tighter) concurrency bound, subprocess timeout and
    # per-IP rate limit, independent of the metadata resolver.
    frame_grab_concurrency: int = 2
    frame_grab_timeout_seconds: int = 20
    frame_grab_rate_per_min: int = 30  # per IP

    # DB pool sizing (API process; worker configures its own engine)
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Auto-captions (worker): faster-whisper model size and CTranslate2
    # compute type. CPU-only int8 is the cheapest accurate configuration;
    # operators can trade accuracy for speed (e.g. "tiny"/"base") via env.
    faster_whisper_model: str = "small"
    faster_whisper_compute_type: str = "int8"

    # YouTube PO tokens (P0-6). Base URL of the bgutil companion HTTP server
    # the bgutil-ytdlp-pot-provider plugin fetches proof-of-origin tokens
    # from: http://localhost:4416 in ECS (sidecar in the same task),
    # http://pot-provider:4416 in docker-compose. Unset (local dev on
    # residential IPs) leaves every yt-dlp invocation unchanged.
    pot_provider_url: str | None = None

    # E2E test seam (env FAKE_MEDIA=1): resolve returns deterministic
    # metadata and the worker generates a local ffmpeg testsrc clip instead
    # of touching the network. NEVER set in production.
    fake_media: bool = False

    # Operational escape hatch for extractor emergencies: extra yt-dlp CLI
    # arguments (shell-lexed, e.g. `--extractor-args
    # "youtube:player_client=default" --proxy http://...`) appended to both
    # the resolve and the worker extraction commands via env var, without a
    # code redeploy. Trusted OPERATOR config (ECS task definition env), never
    # user input.
    ytdlp_extra_args: str | None = None

    def ytdlp_runtime_args(self) -> list[str]:
        """Environment-driven argv fragment shared by every yt-dlp invocation
        (metadata resolve and worker extraction). Empty by default."""
        args: list[str] = []
        if self.pot_provider_url:
            args += [
                "--extractor-args",
                f"youtubepot-bgutilhttp:base_url={self.pot_provider_url}",
            ]
        if self.ytdlp_extra_args:
            args += shlex.split(self.ytdlp_extra_args)
        return args


@lru_cache
def get_settings() -> Settings:
    return Settings()
