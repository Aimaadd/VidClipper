"""Shared publisher contract.

Every platform module implements `publish(req: PublishRequest) -> PublishResult`
and raises PublishError on failure, marking whether a retry could succeed. The
dispatcher (worker/main.py) resolves tokens/media, calls the right publisher,
and applies the same retry semantics used for clip extraction.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class PublishRequest:
    # Local MP4 for upload-based targets (YouTube, X, TikTok FILE_UPLOAD).
    clip_local_path: Path | None
    # Public CDN URL for pull-based targets (Instagram fetches this).
    clip_public_url: str | None
    title: str
    caption: str
    privacy: str
    access_token: str
    # Platform account id where needed (e.g. Instagram business account).
    account_id: str | None = None


@dataclass
class PublishResult:
    external_url: str | None = None
    external_id: str | None = None


class PublishError(RuntimeError):
    """A publish failure.

    retryable: transient (network, 5xx, rate limit) -> the worker retries later.
    Non-retryable (missing scope, invalid media, account ineligible) fails the
    job immediately. user_message is safe to show end users; the exception
    string is for logs only.
    """

    def __init__(self, message: str, *, retryable: bool = True, user_message: str | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.user_message = user_message or "Publishing failed"
