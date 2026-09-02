"""Resolve metadata cache: fresh videos rows are served without yt-dlp (P0-7b)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import Video, utcnow
from app.ratelimit import reset_all_limiters

WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
SHORT_URL = "https://youtu.be/dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


@pytest.fixture()
def fetch_calls(monkeypatch):
    """Replace yt-dlp metadata fetch with a counting fake."""
    calls: list[str] = []

    def fake_fetch(url: str, timeout: int | None = None) -> dict:
        calls.append(url)
        return {
            "id": "dQw4w9WgXcQ",
            "title": "Never Gonna Give You Up",
            "duration": 212.0,
            "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hq720.jpg",
            "channel": "Rick Astley",
        }

    monkeypatch.setattr("app.routes.videos.fetch_metadata", fake_fetch)
    return calls


def test_first_resolve_fetches_and_stamps_resolved_at(client, db_session, fetch_calls):
    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 200
    assert len(fetch_calls) == 1

    video = db_session.scalar(select(Video))
    assert video.source_id == "dQw4w9WgXcQ"
    assert video.resolved_at is not None


def test_second_resolve_within_ttl_skips_fetch(client, fetch_calls):
    first = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    second = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert first.status_code == second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(fetch_calls) == 1


def test_url_variant_hits_the_same_cache_entry(client, fetch_calls):
    client.post("/api/videos/resolve", json={"url": WATCH_URL})
    resp = client.post("/api/videos/resolve", json={"url": SHORT_URL})
    assert resp.status_code == 200
    assert len(fetch_calls) == 1


def test_resolve_after_ttl_expiry_fetches_again(client, db_session, fetch_calls):
    client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert len(fetch_calls) == 1

    video = db_session.scalar(select(Video))
    video.resolved_at = utcnow() - timedelta(seconds=901)
    db_session.commit()

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 200
    assert len(fetch_calls) == 2

    db_session.refresh(video)
    assert utcnow() - video.resolved_at.replace(tzinfo=utcnow().tzinfo) < timedelta(seconds=5)


def test_row_without_resolved_at_is_not_served_from_cache(client, db_session, fetch_calls):
    # Pre-existing row from before the migration backfill: resolved_at is NULL.
    db_session.add(
        Video(
            platform="youtube",
            source_id="dQw4w9WgXcQ",
            source_url=WATCH_URL,
            title="Stale row",
        )
    )
    db_session.commit()

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 200
    assert len(fetch_calls) == 1
