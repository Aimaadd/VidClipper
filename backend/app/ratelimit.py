"""In-process rate limiting (P0-3).

Sliding-window limiter keyed by client IP (or user id for authenticated clip
creation). State lives in process memory: each ECS task enforces its own
limits, so the effective global limit is roughly ``limit x task_count``. That
approximation is acceptable for abuse control; WAF rate rules on the ALB are
the backstop for distributed attacks.
"""

import ipaddress
import math
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import HTTPException, Request

from app.config import get_settings

# All limiter instances, so tests can reset state between cases.
_registry: list["SlidingWindowLimiter"] = []


class SlidingWindowLimiter:
    """Thread-safe sliding-window counter with an injectable clock."""

    def __init__(self, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        _registry.append(self)

    def check(self, key: str, limit: int) -> float | None:
        """Record a hit for ``key`` if under ``limit``.

        Returns None when allowed, otherwise the seconds until the oldest
        hit leaves the window (suitable for Retry-After).
        """
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = self._hits[key] = deque()
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = hits[0] + self.window_seconds - now
                return max(retry_after, 0.0)
            hits.append(now)
            # Opportunistic eviction so the key map doesn't grow without
            # bound with client churn: drop other keys whose windows have
            # fully expired (cheap: only when the map is getting large).
            if len(self._hits) > 10_000:
                stale = [k for k, d in self._hits.items() if not d or d[-1] <= cutoff]
                for k in stale:
                    del self._hits[k]
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


def reset_all_limiters() -> None:
    """Test helper: clear every limiter's state."""
    for limiter in _registry:
        limiter.reset()


def client_ip(request: Request) -> str:
    """Client IP for rate-limit keying.

    We sit behind an ALB, which APPENDS the true peer address as the LAST
    X-Forwarded-For entry; every earlier entry is client-supplied and
    spoofable. Take the last entry and require it to parse as a real IP —
    anything else falls back to the direct peer address.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        candidate = forwarded.rsplit(",", 1)[-1].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


def rate_limited(retry_after_seconds: float) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Too many requests, slow down",
        headers={"Retry-After": str(max(1, math.ceil(retry_after_seconds)))},
    )


def rate_limit(name: str, limit_setting: str, window_seconds: float):
    """Dependency factory: per-IP sliding-window limit.

    ``limit_setting`` is the Settings attribute holding the max hits per
    window, read per-request so env-driven config applies without reload.
    """
    limiter = SlidingWindowLimiter(window_seconds)

    def dependency(request: Request) -> None:
        limit = getattr(get_settings(), limit_setting)
        retry_after = limiter.check(f"{name}:{client_ip(request)}", limit)
        if retry_after is not None:
            raise rate_limited(retry_after)

    return dependency
