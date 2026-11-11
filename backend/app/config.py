import shlex
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://vidclipper:vidclipper@localhost:5432/vidclipper"

    # Finished clips and thumbnails live here (clips/{id}.mp4 / .jpg) and are
    # served by the API under /media. Shared by the api and worker.
    media_dir: Path = Path("data/media")

    # OAuth apps registered for the publish targets you connect on /accounts.
    # A target is connectable once both its id and secret are set; the
    # worker uses the same credentials to refresh expired tokens.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    x_client_id: str | None = None
    x_client_secret: str | None = None
    instagram_app_id: str | None = None
    instagram_app_secret: str | None = None
    # HMAC key for OAuth state + PKCE derivation. Falls back to the
    # provider's client secret when unset.
    state_signing_secret: str | None = None
    # Base URL the API is reachable at. OAuth callbacks are
    # {api_public_url}/api/connect/{target}/callback, and clip URLs are built
    # from it, so set it to an HTTPS tunnel address when a platform needs one
    # (Instagram/TikTok callbacks; Instagram also fetches the clip from it).
    api_public_url: str = "http://localhost:8000"
    # Base URL Instagram downloads clips from (it can't receive uploads and
    # fetches the file itself). Only /media/clips/* needs to be reachable
    # there; defaults to api_public_url. See docs/VPS-SETUP.md.
    media_public_url: str | None = None
    # Where to send the browser after a connect flow completes.
    frontend_base_url: str = "http://localhost:3000"

    cors_origins: str = "http://localhost:3000"

    # Clip constraints
    max_clip_seconds: int = 300
    max_source_duration_seconds: int = 6 * 60 * 60

    # Delete clip files this many days after completion (worker sweep).
    # 0 keeps clips forever.
    clip_retention_days: int = 0

    # Resolve
    resolve_cache_ttl_seconds: int = 900  # serve videos.resolved_at rows this fresh without yt-dlp
    ytdlp_metadata_timeout_seconds: int = 10
    ytdlp_metadata_concurrency: int = 4  # max concurrent yt-dlp metadata subprocesses

    # Preview-frame grabs (region editor). Each grab spawns yt-dlp + ffmpeg,
    # so it gets its own concurrency bound and subprocess timeout.
    frame_grab_concurrency: int = 2
    frame_grab_timeout_seconds: int = 20

    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Auto-captions (worker): faster-whisper model size and CTranslate2
    # compute type. CPU int8 is the cheapest accurate configuration; trade
    # accuracy for speed with "tiny"/"base".
    faster_whisper_model: str = "small"
    faster_whisper_compute_type: str = "int8"

    # Base URL of the bgutil companion server the bgutil-ytdlp-pot-provider
    # plugin fetches YouTube proof-of-origin tokens from (the `pot-provider`
    # compose service). Unset leaves yt-dlp invocations unchanged.
    pot_provider_url: str | None = None

    # E2E test seam (env FAKE_MEDIA=1): resolve returns deterministic
    # metadata and the worker generates a local ffmpeg testsrc clip instead
    # of touching the network.
    fake_media: bool = False

    # Escape hatch for extractor emergencies: extra yt-dlp CLI arguments
    # (shell-lexed, e.g. `--extractor-args "youtube:player_client=default"`)
    # appended to both the resolve and the worker extraction commands.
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
