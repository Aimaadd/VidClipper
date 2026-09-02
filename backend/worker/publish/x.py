"""X (Twitter) publisher (implemented by the publishers workstream)."""

from worker.publish.base import PublishError, PublishRequest, PublishResult


def publish(req: PublishRequest) -> PublishResult:
    raise PublishError("X publisher not implemented", retryable=False)
