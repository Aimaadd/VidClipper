"""Instagram Reels publisher (implemented by the publishers workstream)."""

from worker.publish.base import PublishError, PublishRequest, PublishResult


def publish(req: PublishRequest) -> PublishResult:
    raise PublishError("Instagram publisher not implemented", retryable=False)
