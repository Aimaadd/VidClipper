"""Dispatcher tests for worker.main.process_publish_job.

Uses real DB rows (User/Video/ClipJob/PublishJob) against the shared test
session factory; token resolution, S3 download and the platform publishers
are faked at the worker.main seams.
"""

import json
from pathlib import Path

import pytest

from app.models import (
    ClipJob,
    ClipStatus,
    Platform,
    PlatformConnection,
    PublishJob,
    PublishTarget,
    User,
    Video,
)
from worker import main as worker_main
from worker.main import MessageOutcome
from worker.publish.base import PublishError, PublishResult

FAKE_CLIP_BYTES = b"fake-clip-bytes"
PUBLIC_URL_BASE = "https://cdn.test"


@pytest.fixture()
def worker_db(monkeypatch, session_factory):
    monkeypatch.setattr(worker_main, "SessionLocal", session_factory)
    return session_factory


@pytest.fixture()
def fake_download(monkeypatch):
    """s3_client stand-in recording download_file calls and writing bytes."""
    downloads: list[tuple] = []

    class _S3:
        def download_file(self, bucket, key, filename):
            downloads.append((bucket, key, filename))
            Path(filename).write_bytes(FAKE_CLIP_BYTES)

    monkeypatch.setattr(worker_main, "s3_client", lambda: _S3())
    return downloads


@pytest.fixture()
def fake_public_url(monkeypatch):
    monkeypatch.setattr(
        worker_main, "clip_public_url", lambda key: f"{PUBLIC_URL_BASE}/{key}"
    )


@pytest.fixture()
def worker_sqs(monkeypatch):
    """Fake SQS recording retry resends (queue-age alarm fix)."""
    sent: list[dict] = []

    class _SQS:
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            body = json.loads(MessageBody)
            body["_delay_seconds"] = DelaySeconds
            sent.append(body)

    monkeypatch.setattr(worker_main, "sqs_client", lambda: _SQS())
    return sent


@pytest.fixture()
def fake_token(monkeypatch):
    calls: list[tuple[str, str]] = []

    def fake_get_access_token(db, auth_user_id, provider):
        calls.append((auth_user_id, provider))
        return f"{provider}-token"

    monkeypatch.setattr(worker_main, "get_access_token", fake_get_access_token)
    return calls


def fake_publisher(monkeypatch, target, result=None, side_effect=None):
    """Replace PUBLISHERS[target], recording the PublishRequests it receives."""
    received: list = []

    def fake(req):
        # Snapshot whether the local file existed at call time: the tempdir
        # is deleted when process_publish_job returns.
        received.append((req, req.clip_local_path.exists() if req.clip_local_path else None))
        if side_effect is not None:
            raise side_effect
        return result or PublishResult(external_url="https://ext/1", external_id="ext1")

    monkeypatch.setitem(worker_main.PUBLISHERS, target, fake)
    return received


def make_publish_job(
    session_factory,
    target: PublishTarget = PublishTarget.youtube,
    status: ClipStatus = ClipStatus.queued,
    privacy: str = "private",
    with_instagram_connection: bool = False,
) -> str:
    with session_factory() as db:
        user = User(auth_user_id="user_ba1")
        video = Video(
            platform=Platform.youtube,
            source_url="https://www.youtube.com/watch?v=abc123",
            source_id="abc123",
            title="Source video",
        )
        clip = ClipJob(
            video=video,
            user=user,
            start_seconds=5.0,
            end_seconds=15.0,
            status=ClipStatus.completed,
            s3_key="clips/clip-1.mp4",
        )
        job = PublishJob(
            clip=clip,
            user=user,
            target=target,
            status=status,
            title="My publish title",
            caption="the caption",
            privacy=privacy,
        )
        rows = [user, video, clip, job]
        if with_instagram_connection:
            rows.append(
                PlatformConnection(
                    user=user,
                    platform="instagram",
                    access_token="ig-secret-token",
                    external_account_id="ig-acct-42",
                )
            )
        db.add_all(rows)
        db.commit()
        return job.id


def get_job(session_factory, job_id: str) -> PublishJob:
    with session_factory() as db:
        return db.get(PublishJob, job_id)


def test_success_completes_job_and_deletes_message(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db)
    received = fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        result=PublishResult(
            external_url="https://www.youtube.com/watch?v=v9", external_id="v9"
        ),
    )

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.external_url == "https://www.youtube.com/watch?v=v9"
    assert job.external_id == "v9"
    assert job.error is None
    assert job.completed_at is not None

    # The clip was downloaded from S3 and handed to the publisher as a file.
    assert len(fake_download) == 1
    assert fake_download[0][1] == "clips/clip-1.mp4"
    (req, file_existed), = received
    assert file_existed is True
    assert req.access_token == "google-token"  # youtube -> Better Auth "google"
    assert req.title == "My publish title"
    assert req.caption == "the caption"
    assert req.privacy == "private"
    assert fake_token == [("user_ba1", "google")]


def test_retryable_failure_below_limit_requeues_via_fresh_message(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token, worker_sqs
):
    """Queue-age alarm fix: the old message is deleted and a fresh one sent
    with an explicit attempt counter instead of retaining the aging one."""
    job_id = make_publish_job(worker_db)
    fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        side_effect=PublishError(
            "HTTP 503 from platform: raw body", retryable=True, user_message="Try again later"
        ),
    )

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE  # old message deleted...
    assert worker_sqs == [
        {"kind": "publish", "publish_job_id": job_id, "attempt": 2, "_delay_seconds": 120}
    ]  # ...replaced by a fresh, backoff-delayed one carrying the attempt counter
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.queued
    assert job.error == "Try again later"  # user_message only, no raw body


def test_retryable_failure_resend_error_retains_message(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db)
    fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        side_effect=PublishError("HTTP 503", retryable=True, user_message="Try again later"),
    )

    class BrokenSQS:
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            raise RuntimeError("sqs down")

    monkeypatch.setattr(worker_main, "sqs_client", lambda: BrokenSQS())

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.RETAIN  # fallback: visibility redelivery
    assert get_job(worker_db, job_id).status == ClipStatus.queued


def test_retryable_failure_at_limit_fails_and_deletes(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db)
    fake_publisher(
        monkeypatch,
        PublishTarget.youtube,
        side_effect=PublishError("HTTP 503: raw body", retryable=True, user_message="Try again later"),
    )

    outcome = worker_main.process_publish_job(job_id, receive_count=worker_main.MAX_RECEIVE_COUNT)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Try again later"
    assert job.completed_at is not None


def test_permanent_failure_fails_and_deletes_on_first_attempt(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db, target=PublishTarget.x)
    fake_publisher(
        monkeypatch,
        PublishTarget.x,
        side_effect=PublishError(
            "HTTP 403: raw forbidden body", retryable=False, user_message="Reconnect your X account to publish"
        ),
    )

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your X account to publish"
    assert "raw forbidden body" not in job.error


def test_missing_oauth_token_is_permanent_failure(
    monkeypatch, worker_db, fake_download, fake_public_url
):
    job_id = make_publish_job(worker_db)
    received = fake_publisher(monkeypatch, PublishTarget.youtube)

    def no_token(db, auth_user_id, provider):
        raise worker_main.OAuthTokenUnavailableError("no google token for user")

    monkeypatch.setattr(worker_main, "get_access_token", no_token)

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your youtube account to publish"
    assert received == []  # never reached the publisher
    assert fake_download == []  # nor the S3 download


def test_instagram_uses_public_url_and_skips_download(
    monkeypatch, worker_db, fake_download, fake_public_url
):
    job_id = make_publish_job(
        worker_db, target=PublishTarget.instagram, with_instagram_connection=True
    )
    received = fake_publisher(monkeypatch, PublishTarget.instagram)

    def unexpected_token_call(db, auth_user_id, provider):
        raise AssertionError("Instagram must not use Better Auth provider tokens")

    monkeypatch.setattr(worker_main, "get_access_token", unexpected_token_call)

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    assert fake_download == []  # pull-based: no local download
    (req, file_existed), = received
    assert file_existed is None  # no clip_local_path at all
    assert req.clip_local_path is None
    assert req.clip_public_url == f"{PUBLIC_URL_BASE}/clips/clip-1.mp4"
    assert req.access_token == "ig-secret-token"
    assert req.account_id == "ig-acct-42"
    assert get_job(worker_db, job_id).status == ClipStatus.completed


def test_instagram_without_connection_fails_permanently(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(
        worker_db, target=PublishTarget.instagram, with_instagram_connection=False
    )
    received = fake_publisher(monkeypatch, PublishTarget.instagram)

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Reconnect your Instagram account to publish"
    assert received == []


def test_completed_publish_job_is_skipped(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db, status=ClipStatus.completed)
    received = fake_publisher(monkeypatch, PublishTarget.youtube)

    outcome = worker_main.process_publish_job(job_id, receive_count=2)

    assert outcome is MessageOutcome.DELETE
    assert received == []
    assert fake_download == []


def test_missing_publish_job_is_deleted(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    outcome = worker_main.process_publish_job("no-such-job", receive_count=1)
    assert outcome is MessageOutcome.DELETE


def test_publish_job_with_unfinished_clip_fails(
    monkeypatch, worker_db, fake_download, fake_public_url, fake_token
):
    job_id = make_publish_job(worker_db)
    with worker_db() as db:
        job = db.get(PublishJob, job_id)
        clip = db.get(ClipJob, job.clip_id)
        clip.s3_key = None
        db.commit()
    received = fake_publisher(monkeypatch, PublishTarget.youtube)

    outcome = worker_main.process_publish_job(job_id, receive_count=1)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Clip is unavailable"
    assert received == []
