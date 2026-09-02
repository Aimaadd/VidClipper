"""Per-platform publishers. Each module exposes publish(req) -> PublishResult."""

from app.models import PublishTarget
from worker.publish.base import PublishError, PublishRequest, PublishResult
from worker.publish import instagram, tiktok, x, youtube

PUBLISHERS = {
    PublishTarget.youtube: youtube.publish,
    PublishTarget.tiktok: tiktok.publish,
    PublishTarget.x: x.publish,
    PublishTarget.instagram: instagram.publish,
}

__all__ = ["PUBLISHERS", "PublishError", "PublishRequest", "PublishResult"]
