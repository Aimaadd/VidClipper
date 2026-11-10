"""Publish jobs in the worker: token resolution, local clip file handoff,
Instagram's pull-from-URL path, and retry/failure handling.

Real DB rows against the shared test session factory; token lookup and the
platform publishers are faked at the worker.main seams.
"""

import pytest

from app.models import (
    ClipJob,
    ClipStatus,
    Platform,
    PlatformConnection,
    PublishJob,
    PublishTarget,
    Video,
)
from worker import main as worker_main
from worker.publish.base import PublishError, PublishResult

CLIP_BYTES = b"fake-clip-bytes"


@pytest.fixture()
def worker_db(monkeypatch, session_factory):
    monkeypatch.setattr(worker_main, "SessionLocal", session_factory)
    return session_factory


@pytest.fixture()
def fake_token(monkeypatch):
    calls: list[PublishTarget] = []

    def fake_get_access_token(db, target):
        calls.append(target)
        return f"{target.value}-token", None

    monkeypatch.setattr(worker_main, "get_access_token", fake_get_access_token)
    return calls


def fake_publisher(monkeypatch, target, result=None, side_effect=None):
    """Replace PUBLISHERS[target], recording the PublishRequests it receives
    and whether the clip file existed when it was called."""
    received: list = []

    def fake(req):
        received.append(
            (req, req.clip_local_path.read_bytes() if req.clip_local_path else None)
        )
        if side_effect is not None:
            raise side_effect
        return result or PublishResult(external_url="https://ext/1", external_id="ext1")

    monkeypatch.setitem(worker_main.PUBLISHERS, target, fake)
    return received


def make_publish_job(
    session_factory,
    media_dir,
    target: PublishTarget = PublishTarget.youtube,
    *,
    attempts: int = 0,
    with_file: bool = True,
    with_instagram_connection: bool = False,
) -> str:
    with session_factory() as db:
        video = Video(
            platform=Platform.youtube,
            source_url="https://www.youtube.com/watch?v=abc123",
            source_id="abc123",
            title="Source video",
        )
        clip = ClipJob(video=video, start_seconds=5.0, end_seconds=15.0, status=ClipStatus.completed)
        db.add_all([video, clip])
        db.flush()
        clip.media_key = f"clips/{clip.id}.mp4"
        if with_file:
            (media_dir / "clips").mkdir(parents=True, exist_ok=True)
            (media_dir / clip.media_key).write_bytes(CLIP_BYTES)
        job = PublishJob(
            clip=clip,
            target=target,
            attempts=attempts,
            title="My publish title",
            caption="the caption",
            privacy="private",
        )
        db.add(job)
        if with_instagram_connection:
            db.add(
                PlatformConnection(
                    platform="instagram",
                    access_token="ig-secret-token",
                    external_account_id="ig-acct-42",
                )
            )
        db.commit()
        return job.id


def get_job(session_factory, job_id: str) -> PublishJob:
    with session_factory() as db:
        return db.get(PublishJob, job_id)


def test_success_hands_the_local_file_to_the_publisher(
    monkeypatch, worker_db, media_dir, fake_token
):
    job_id = make_publish_job(worker_db, media_dir)
    received = fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        result=PublishResult(external_url="https://www.youtube.com/watch?v=v9", external_id="v9"),
    )

    assert worker_main.run_once() == ("publish", job_id)

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert (job.external_url, job.external_id, job.error) == (
        "https://www.youtube.com/watch?v=v9",
        "v9",
        None,
    )
    assert job.completed_at is not None
    ((req, file_bytes),) = received
    assert file_bytes == CLIP_BYTES
    assert (req.access_token, req.title, req.caption, req.privacy) == (
        "youtube-token",
        "My publish title",
        "the caption",
        "private",
    )
    assert fake_token == [PublishTarget.youtube]


def test_retryable_failure_requeues_with_the_user_message(
    monkeypatch, worker_db, media_dir, fake_token
):
    job_id = make_publish_job(worker_db, media_dir)
    fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        side_effect=PublishError(
            "HTTP 503 from platform: raw body", retryable=True, user_message="Try again later"
        ),
    )
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.queued
    assert job.available_at is not None
    assert job.error == "Try again later"  # user_message only, no raw body


def test_retryable_failure_on_the_last_attempt_fails(
    monkeypatch, worker_db, media_dir, fake_token
):
    job_id = make_publish_job(worker_db, media_dir, attempts=worker_main.MAX_ATTEMPTS - 1)
    fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        side_effect=PublishError("HTTP 503", retryable=True, user_message="Try again later"),
    )
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Try again later"
    assert job.completed_at is not None


def test_permanent_failure_fails_on_the_first_attempt(
    monkeypatch, worker_db, media_dir, fake_token
):
    job_id = make_publish_job(worker_db, media_dir, target=PublishTarget.x)
    fake_publisher(
        monkeypatch,
        PublishTarget.x,
        side_effect=PublishError(
            "HTTP 403: raw forbidden body",
            retryable=False,
            user_message="Reconnect your X account to publish",
        ),
    )
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your X account to publish"


def test_missing_oauth_token_fails_without_calling_the_publisher(
    monkeypatch, worker_db, media_dir
):
    job_id = make_publish_job(worker_db, media_dir)
    received = fake_publisher(monkeypatch, PublishTarget.youtube)

    def no_token(db, target):
        raise worker_main.OAuthTokenUnavailableError("no youtube connection")

    monkeypatch.setattr(worker_main, "get_access_token", no_token)
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your youtube account to publish"
    assert received == []


def test_transient_token_refresh_failure_is_retried(monkeypatch, worker_db, media_dir):
    job_id = make_publish_job(worker_db, media_dir)
    fake_publisher(monkeypatch, PublishTarget.youtube)

    def flaky(db, target):
        raise worker_main.ConnectionsError("refresh request timed out")

    monkeypatch.setattr(worker_main, "get_access_token", flaky)
    worker_main.run_once()
    assert get_job(worker_db, job_id).status == ClipStatus.queued


def test_instagram_gets_the_public_url_instead_of_the_file(monkeypatch, worker_db, media_dir):
    job_id = make_publish_job(
        worker_db, media_dir, target=PublishTarget.instagram, with_instagram_connection=True
    )
    received = fake_publisher(monkeypatch, PublishTarget.instagram)
    worker_main.run_once()

    ((req, file_bytes),) = received
    assert req.clip_local_path is None and file_bytes is None
    with worker_db() as db:
        clip_id = db.get(PublishJob, job_id).clip_id
    assert req.clip_public_url == f"http://localhost:8000/media/clips/{clip_id}.mp4"
    assert (req.access_token, req.account_id) == ("ig-secret-token", "ig-acct-42")
    assert get_job(worker_db, job_id).status == ClipStatus.completed


def test_instagram_without_a_connection_fails(monkeypatch, worker_db, media_dir):
    job_id = make_publish_job(worker_db, media_dir, target=PublishTarget.instagram)
    received = fake_publisher(monkeypatch, PublishTarget.instagram)
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your instagram account to publish"
    assert received == []


def test_clip_file_missing_from_disk_fails(monkeypatch, worker_db, media_dir, fake_token):
    job_id = make_publish_job(worker_db, media_dir, with_file=False)
    received = fake_publisher(monkeypatch, PublishTarget.youtube)
    worker_main.run_once()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Clip is unavailable"
    assert received == []


def test_missing_publish_job_is_a_no_op(worker_db):
    worker_main.process_publish_job("no-such-job")  # must not raise
