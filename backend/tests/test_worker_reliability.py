"""Worker reliability tests: idempotency, retry semantics, reconciliation sweep.

Uses the shared conftest fixtures (session_factory, fake_sqs) plus local
fixtures that point worker.main at the test DB and fake AWS clients.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.models import ClipJob, ClipStatus, Platform, Video
from worker import main as worker_main
from worker.clipper import ClipExtractionError


# ---------------------------------------------------------------------------
# Local fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def worker_db(monkeypatch, session_factory):
    monkeypatch.setattr(worker_main, "SessionLocal", session_factory)
    return session_factory


@pytest.fixture()
def worker_s3(monkeypatch):
    uploads: list[tuple] = []

    class _S3:
        def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
            uploads.append((Filename, Bucket, Key, ExtraArgs))

    monkeypatch.setattr(worker_main, "s3_client", lambda: _S3())
    return uploads


class LoopExit(Exception):
    """Raised by the fake queue to break out of run_forever."""


class FakeWorkerQueue:
    """Delivers a fixed list of messages, then stops the loop."""

    def __init__(self, messages):
        self.pending = list(messages)
        self.deleted: list[str] = []
        self.receive_kwargs: dict | None = None

    def receive_message(self, **kwargs):
        self.receive_kwargs = kwargs
        if not self.pending:
            raise LoopExit
        return {"Messages": [self.pending.pop(0)]}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)


def sqs_message(job_id: str, receive_count: int = 1, handle: str = "rh-1") -> dict:
    return {
        "Body": json.dumps({"clip_job_id": job_id}),
        "ReceiptHandle": handle,
        "Attributes": {"ApproximateReceiveCount": str(receive_count)},
    }


def drive_worker(monkeypatch, queue: FakeWorkerQueue) -> None:
    """Run run_forever until the fake queue is drained."""
    monkeypatch.setattr(worker_main, "sqs_client", lambda: queue)
    with pytest.raises(LoopExit):
        worker_main.run_forever()


def make_job(
    session_factory,
    status: ClipStatus = ClipStatus.queued,
    age_seconds: float | None = None,
) -> str:
    with session_factory() as db:
        video = Video(
            platform=Platform.youtube,
            source_url="https://www.youtube.com/watch?v=abc123",
            source_id="abc123",
        )
        job = ClipJob(video=video, start_seconds=5.0, end_seconds=15.0, status=status)
        db.add_all([video, job])
        db.commit()
        if age_seconds is not None:
            job.updated_at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
            db.commit()
        return job.id


def get_job(session_factory, job_id: str) -> ClipJob:
    with session_factory() as db:
        return db.get(ClipJob, job_id)


def patch_extract(monkeypatch, side_effect=None):
    """Replace extract_clip: raises side_effect if given, else succeeds."""
    calls: list[tuple] = []

    def fake_extract(source_url, start, end, output_dir, **kwargs):
        calls.append((source_url, start, end))
        if side_effect is not None:
            raise side_effect
        output = Path(output_dir) / "clip.mp4"
        output.write_bytes(b"\x00")
        return output

    monkeypatch.setattr(worker_main, "extract_clip", fake_extract)
    return calls


# ---------------------------------------------------------------------------
# Idempotency guard
# ---------------------------------------------------------------------------


def test_completed_job_redelivered_is_skipped_and_deleted(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db, status=ClipStatus.completed)
    calls = patch_extract(monkeypatch)
    queue = FakeWorkerQueue([sqs_message(job_id)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    assert calls == []  # no re-extraction
    assert worker_s3 == []
    assert get_job(worker_db, job_id).status == ClipStatus.completed


def test_missing_job_message_is_deleted(monkeypatch, worker_db, worker_s3):
    calls = patch_extract(monkeypatch)
    queue = FakeWorkerQueue([sqs_message("no-such-job")])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    assert calls == []


def test_fresh_processing_job_is_skipped_without_delete(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db, status=ClipStatus.processing, age_seconds=60)
    calls = patch_extract(monkeypatch)
    queue = FakeWorkerQueue([sqs_message(job_id)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == []  # left for visibility-timeout redelivery
    assert calls == []
    assert get_job(worker_db, job_id).status == ClipStatus.processing


def test_stale_processing_job_is_reprocessed(monkeypatch, worker_db, worker_s3):
    # Older than the 15-minute ownership window but younger than the
    # 30-minute sweep threshold: the guard must let this one through.
    job_id = make_job(worker_db, status=ClipStatus.processing, age_seconds=20 * 60)
    calls = patch_extract(monkeypatch)
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=2)])

    drive_worker(monkeypatch, queue)

    assert len(calls) == 1
    assert queue.deleted == ["rh-1"]
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.s3_key == f"clips/{job_id}.mp4"
    assert len(worker_s3) == 1


def test_receive_requests_approximate_receive_count(monkeypatch, worker_db):
    queue = FakeWorkerQueue([])
    drive_worker(monkeypatch, queue)
    assert queue.receive_kwargs["AttributeNames"] == ["ApproximateReceiveCount"]


# ---------------------------------------------------------------------------
# Retry semantics
# ---------------------------------------------------------------------------


def test_retryable_failure_below_limit_requeues_and_keeps_message(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError(
            "Clip extraction failed, will retry", retryable=True, stderr_tail="HTTP Error 403"
        ),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=1)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == []  # kept so the visibility timeout redelivers
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.queued
    assert job.error == "Clip extraction failed, will retry"


def test_retryable_failure_at_limit_fails_and_deletes(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=3)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Clip extraction failed, will retry"


def test_permanent_failure_fails_and_deletes_on_first_attempt(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError(
            "Video unavailable", retryable=False, stderr_tail="ERROR: Video unavailable"
        ),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=1)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Video unavailable"  # sanitized, no raw stderr


def test_unexpected_exception_leaves_message(monkeypatch, worker_db, worker_s3):
    queue = FakeWorkerQueue(
        [{"Body": "not-json{{", "ReceiptHandle": "rh-1", "Attributes": {}}]
    )
    drive_worker(monkeypatch, queue)
    assert queue.deleted == []  # left for redrive/DLQ


# ---------------------------------------------------------------------------
# Reconciliation sweep (P0-5)
# ---------------------------------------------------------------------------


def test_sweep_reenqueues_stale_queued_job(worker_db, fake_sqs):
    job_id = make_job(worker_db, status=ClipStatus.queued, age_seconds=20 * 60)

    worker_main.run_reconciliation_sweep()

    assert len(fake_sqs.sent) == 1
    assert json.loads(fake_sqs.sent[0]["MessageBody"]) == {"clip_job_id": job_id}
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.queued
    assert worker_main._age_seconds(job.updated_at) < 60  # touched by the sweep


def test_sweep_fails_stale_processing_job(worker_db, fake_sqs):
    job_id = make_job(worker_db, status=ClipStatus.processing, age_seconds=40 * 60)

    worker_main.run_reconciliation_sweep()

    assert fake_sqs.sent == []
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Processing timed out"


def test_sweep_leaves_fresh_jobs_untouched(worker_db, fake_sqs):
    queued_id = make_job(worker_db, status=ClipStatus.queued, age_seconds=60)
    processing_id = make_job(worker_db, status=ClipStatus.processing, age_seconds=60)

    worker_main.run_reconciliation_sweep()

    assert fake_sqs.sent == []
    assert get_job(worker_db, queued_id).status == ClipStatus.queued
    assert get_job(worker_db, processing_id).status == ClipStatus.processing


def test_sweep_errors_do_not_kill_the_loop(monkeypatch, worker_db):
    def boom():
        raise RuntimeError("db exploded")

    monkeypatch.setattr(worker_main, "run_reconciliation_sweep", boom)
    queue = FakeWorkerQueue([])
    # Must reach receive_message (LoopExit) despite the sweep failing.
    drive_worker(monkeypatch, queue)
