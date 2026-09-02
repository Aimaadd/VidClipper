"""yt-dlp concurrency bound: busy semaphore -> ResolverBusyError -> HTTP 503 (P0-7c)."""

import threading

import pytest

import app.ytdlp as ytdlp
from app.ratelimit import reset_all_limiters
from app.ytdlp import ResolverBusyError

WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


def test_fetch_metadata_raises_busy_when_semaphore_exhausted(monkeypatch):
    semaphore = threading.Semaphore(1)
    monkeypatch.setattr(ytdlp, "_semaphore", semaphore)
    monkeypatch.setattr(ytdlp, "_SEMAPHORE_ACQUIRE_TIMEOUT_SECONDS", 0.05)

    assert semaphore.acquire(blocking=False)  # exhaust it, as concurrent resolves would
    try:
        with pytest.raises(ResolverBusyError):
            ytdlp.fetch_metadata(WATCH_URL)
    finally:
        semaphore.release()


def test_semaphore_released_after_use(monkeypatch):
    semaphore = threading.Semaphore(1)
    monkeypatch.setattr(ytdlp, "_semaphore", semaphore)
    monkeypatch.setattr(
        ytdlp.subprocess,
        "run",
        lambda *a, **kw: type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})(),
    )

    assert ytdlp.fetch_metadata(WATCH_URL) == {}
    # The slot must be free again for the next caller.
    assert semaphore.acquire(blocking=False)
    semaphore.release()


def test_busy_resolver_maps_to_503(client, monkeypatch):
    def busy(url, timeout=None):
        raise ResolverBusyError("Resolver busy, try again shortly")

    monkeypatch.setattr("app.routes.videos.fetch_metadata", busy)

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 503
    assert resp.json()["detail"] == "Resolver busy, try again shortly"
    assert "Retry-After" in resp.headers
