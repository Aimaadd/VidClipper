"""Video dedup upsert (P2-5): a resolve that loses the insert race under
uq_video_platform_source adopts the winner row instead of 500ing."""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Platform, Video
from app.ratelimit import reset_all_limiters

WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


@pytest.fixture()
def fetch_calls(monkeypatch):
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


def test_insert_race_adopts_the_winner_row(client, db_session, fetch_calls, monkeypatch):
    """Force the select-then-insert race: the request's first commit raises
    IntegrityError after a concurrent resolve inserted the same
    (platform, source_id); the handler must re-select and update that row."""
    real_commit = Session.commit
    raced = {"done": False}

    def racing_commit(session):
        if not raced["done"]:
            raced["done"] = True
            session.rollback()
            # The concurrent "winner" resolve lands its row first.
            db_session.add(
                Video(
                    platform=Platform.youtube,
                    source_id="dQw4w9WgXcQ",
                    source_url=WATCH_URL,
                    title="winner row, metadata pending",
                )
            )
            real_commit(db_session)
            raise IntegrityError(
                "INSERT INTO videos", {}, Exception("UNIQUE constraint failed")
            )
        return real_commit(session)

    monkeypatch.setattr(Session, "commit", racing_commit)

    resp = client.post("/api/videos/resolve", json={"url": WATCH_URL})
    assert resp.status_code == 200

    db_session.expire_all()
    rows = db_session.scalars(select(Video)).all()
    assert len(rows) == 1  # no duplicate row was created
    winner = rows[0]
    assert resp.json()["id"] == winner.id
    # The losing request still applied the freshly fetched metadata.
    assert winner.title == "Never Gonna Give You Up"
    assert winner.resolved_at is not None


def test_integrity_error_without_a_winner_row_propagates(
    client, db_session, fetch_calls, monkeypatch
):
    """A non-dedup IntegrityError (no conflicting row exists) is not
    swallowed into an empty re-select loop."""
    real_commit = Session.commit
    raced = {"done": False}

    def failing_commit(session):
        if not raced["done"]:
            raced["done"] = True
            session.rollback()
            raise IntegrityError("INSERT INTO videos", {}, Exception("boom"))
        return real_commit(session)

    monkeypatch.setattr(Session, "commit", failing_commit)

    with pytest.raises(IntegrityError):
        client.post("/api/videos/resolve", json={"url": WATCH_URL})
