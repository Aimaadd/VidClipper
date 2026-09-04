"""Worker reliability tests: idempotency, retry semantics, reconciliation
sweep, visibility heartbeat, receive backoff and job summary logging.

Uses the shared conftest fixtures (session_factory, fake_sqs) plus local
fixtures that point worker.main at the test DB and fake AWS clients.
"""

import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.models import ClipJob, ClipStatus, Platform, Video
from worker import main as worker_main
from worker.clipper import ClipExtractionError, ExtractionResult
from worker.main import MessageOutcome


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


@pytest.fixture()
def worker_sqs(monkeypatch):
    """Fake SQS for tests that call process_job directly (retry resends go
    through worker_main.sqs_client)."""
    sent: list[dict] = []

    class _SQS:
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            body = json.loads(MessageBody)
            body["_delay_seconds"] = DelaySeconds
            sent.append(body)

    monkeypatch.setattr(worker_main, "sqs_client", lambda: _SQS())
    return sent


@pytest.fixture(autouse=True)
def fake_thumbnail(monkeypatch):
    """Stub the poster-frame generator (real ffmpeg would choke on the 1-byte
    fake clips). Tests override it to exercise the failure path."""
    calls: list[tuple] = []

    def fake(clip_path, output_dir):
        calls.append((clip_path, output_dir))
        thumb = Path(output_dir) / "thumb.jpg"
        thumb.write_bytes(b"\xff\xd8")
        return thumb

    monkeypatch.setattr(worker_main, "generate_thumbnail", fake)
    return calls


@pytest.fixture(autouse=True)
def quiet_libass_probe(monkeypatch):
    """Keep run_forever's startup ffmpeg-filters probe out of unit tests.

    Yields the real function so the probe's own tests can still call it."""
    original = worker_main.warn_if_ass_filter_missing
    monkeypatch.setattr(worker_main, "warn_if_ass_filter_missing", lambda: None)
    return original


class LoopExit(BaseException):
    """Raised by the fake queue to break out of run_forever.

    BaseException so run_forever's `except Exception` receive-backoff guard
    (P1-4) doesn't swallow it.
    """


class FakeWorkerQueue:
    """Delivers a fixed list of messages, then stops the loop."""

    def __init__(self, messages):
        self.pending = list(messages)
        self.deleted: list[str] = []
        self.sent: list[dict] = []  # retry resends land here, not in pending
        self.receive_kwargs: dict | None = None
        self.visibility_changes: list[dict] = []

    def receive_message(self, **kwargs):
        self.receive_kwargs = kwargs
        if not self.pending:
            raise LoopExit
        return {"Messages": [self.pending.pop(0)]}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)

    def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
        body = json.loads(MessageBody)
        body["_delay_seconds"] = DelaySeconds
        self.sent.append(body)

    def change_message_visibility(self, **kwargs):
        self.visibility_changes.append(kwargs)


def sqs_message(
    job_id: str,
    receive_count: int = 1,
    handle: str = "rh-1",
    attempt: int | None = None,
) -> dict:
    body: dict = {"clip_job_id": job_id}
    if attempt is not None:
        body["attempt"] = attempt
    return {
        "Body": json.dumps(body),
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
        # Unique per call: videos now enforce unique (platform, source_id).
        source_id = f"abc-{uuid.uuid4().hex[:10]}"
        video = Video(
            platform=Platform.youtube,
            source_url=f"https://www.youtube.com/watch?v={source_id}",
            source_id=source_id,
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


def fake_extraction_result(output_dir) -> ExtractionResult:
    output = Path(output_dir) / "clip.mp4"
    output.write_bytes(b"\x00")
    return ExtractionResult(
        output=output,
        mode="copy",
        download_seconds=0.5,
        process_seconds=0.1,
        output_bytes=1,
    )


def patch_extract(monkeypatch, side_effect=None):
    """Replace extract_clip: raises side_effect if given, else succeeds."""
    calls: list[tuple] = []

    def fake_extract(source_url, start, end, output_dir, **kwargs):
        calls.append((source_url, start, end))
        if side_effect is not None:
            raise side_effect
        return fake_extraction_result(output_dir)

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
    assert len(worker_s3) == 2  # clip + thumbnail


def test_receive_requests_approximate_receive_count(monkeypatch, worker_db):
    queue = FakeWorkerQueue([])
    drive_worker(monkeypatch, queue)
    assert queue.receive_kwargs["AttributeNames"] == ["ApproximateReceiveCount"]


# ---------------------------------------------------------------------------
# Retry semantics
# ---------------------------------------------------------------------------


def test_retryable_failure_below_limit_requeues_via_fresh_message(
    monkeypatch, worker_db, worker_s3
):
    """Queue-age alarm fix: instead of retaining the message (which ages
    invisibly up to the 900s visibility timeout), the old message is deleted
    and a fresh one sent with an explicit attempt counter."""
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError(
            "Clip extraction failed, will retry", retryable=True, stderr_tail="HTTP Error 403"
        ),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=1)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]  # old message removed immediately
    # Backoff: attempt 2 is delayed 120s so retries don't burn back-to-back
    # against the same transient condition (delayed messages stay invisible
    # to the queue-age alarm).
    assert queue.sent == [
        {"clip_job_id": job_id, "attempt": 2, "_delay_seconds": 120}
    ]
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.queued
    assert job.error == "Clip extraction failed, will retry"


def test_attempt_counter_from_body_propagates_on_resend(
    monkeypatch, worker_db, worker_s3
):
    """A resent message's ApproximateReceiveCount restarts at 1; the body's
    attempt counter must take precedence."""
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=1, attempt=2)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    assert queue.sent == [
        {"clip_job_id": job_id, "attempt": 3, "_delay_seconds": 180}
    ]
    assert get_job(worker_db, job_id).status == ClipStatus.queued


def test_retryable_failure_at_attempt_cap_fails_and_deletes(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=1, attempt=3)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    assert queue.sent == []  # cap reached: no further retry
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Clip extraction failed, will retry"


def test_retryable_failure_at_limit_fails_and_deletes(
    monkeypatch, worker_db, worker_s3
):
    """Old-style message without a body attempt counter: the receive count
    still caps retries (backward compatibility)."""
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )
    queue = FakeWorkerQueue([sqs_message(job_id, receive_count=3)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == ["rh-1"]
    assert queue.sent == []
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.error == "Clip extraction failed, will retry"


def test_resend_failure_falls_back_to_retaining_the_message(
    monkeypatch, worker_db, worker_s3
):
    """If the fresh retry message cannot be sent, keep the old one so the
    visibility timeout still redelivers (at-least-once preserved)."""
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )

    class NoSendQueue(FakeWorkerQueue):
        def send_message(self, QueueUrl, MessageBody, DelaySeconds=0):
            raise RuntimeError("sqs send down")

    queue = NoSendQueue([sqs_message(job_id, receive_count=1)])

    drive_worker(monkeypatch, queue)

    assert queue.deleted == []  # retained for visibility-timeout redelivery
    assert get_job(worker_db, job_id).status == ClipStatus.queued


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


# ---------------------------------------------------------------------------
# Visibility heartbeat (P1-9)
# ---------------------------------------------------------------------------


class RecordingHeartbeatSQS:
    def __init__(self, fail=False):
        self.calls: list[dict] = []
        self.fail = fail

    def change_message_visibility(self, **kwargs):
        if self.fail:
            raise RuntimeError("message no longer exists")
        self.calls.append(kwargs)


def test_heartbeat_extends_visibility_until_stopped():
    sqs = RecordingHeartbeatSQS()
    hb = worker_main.VisibilityHeartbeat(sqs, "queue-url", "rh-9", interval_seconds=0.01)
    hb.start()
    time.sleep(0.1)
    hb.stop()

    count = len(sqs.calls)
    assert count >= 2
    assert sqs.calls[0] == {
        "QueueUrl": "queue-url",
        "ReceiptHandle": "rh-9",
        "VisibilityTimeout": worker_main.VISIBILITY_TIMEOUT_SECONDS,
    }

    time.sleep(0.05)
    assert len(sqs.calls) == count  # no extensions after stop()


def test_heartbeat_stops_quietly_when_message_is_gone():
    sqs = RecordingHeartbeatSQS(fail=True)
    hb = worker_main.VisibilityHeartbeat(sqs, "queue-url", "rh-9", interval_seconds=0.01)
    hb.start()
    time.sleep(0.05)
    hb.stop()  # must not raise
    assert not hb._thread.is_alive()
    assert sqs.calls == []


def test_run_forever_heartbeats_during_processing(monkeypatch, worker_db, worker_s3):
    job_id = make_job(worker_db)
    monkeypatch.setattr(worker_main, "HEARTBEAT_INTERVAL_SECONDS", 0.01)

    def slow_extract(source_url, start, end, output_dir, **kwargs):
        time.sleep(0.08)
        return fake_extraction_result(output_dir)

    monkeypatch.setattr(worker_main, "extract_clip", slow_extract)
    queue = FakeWorkerQueue([sqs_message(job_id)])

    drive_worker(monkeypatch, queue)

    assert len(queue.visibility_changes) >= 1
    change = queue.visibility_changes[0]
    assert change["ReceiptHandle"] == "rh-1"
    assert change["VisibilityTimeout"] == 900
    # Heartbeat stopped with the job: the final receive (which raised
    # LoopExit) must not have accumulated further extensions afterwards.
    settled = len(queue.visibility_changes)
    time.sleep(0.05)
    assert len(queue.visibility_changes) == settled


# ---------------------------------------------------------------------------
# Receive backoff (P1-4)
# ---------------------------------------------------------------------------


def test_receive_errors_back_off_exponentially_and_reset(monkeypatch, worker_db):
    sleeps: list[float] = []
    monkeypatch.setattr(worker_main.time, "sleep", lambda s: sleeps.append(s))

    class FlakyQueue:
        """Two failures, one success (resets backoff), one failure, then exit."""

        def __init__(self):
            self.script = [
                RuntimeError("sqs down"),
                RuntimeError("sqs down"),
                {"Messages": []},
                RuntimeError("sqs down"),
                LoopExit(),
            ]

        def receive_message(self, **kwargs):
            item = self.script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        def delete_message(self, **kwargs):
            pass

    monkeypatch.setattr(worker_main, "sqs_client", lambda: FlakyQueue())
    with pytest.raises(LoopExit):
        worker_main.run_forever()

    assert sleeps == [1.0, 2.0, 1.0]  # doubles per failure, resets on success


def test_receive_backoff_is_capped(monkeypatch, worker_db):
    sleeps: list[float] = []
    monkeypatch.setattr(worker_main.time, "sleep", lambda s: sleeps.append(s))

    class AlwaysDownQueue:
        def __init__(self):
            self.failures = 0

        def receive_message(self, **kwargs):
            self.failures += 1
            if self.failures > 8:
                raise LoopExit()
            raise RuntimeError("sqs down")

    monkeypatch.setattr(worker_main, "sqs_client", lambda: AlwaysDownQueue())
    with pytest.raises(LoopExit):
        worker_main.run_forever()

    assert sleeps == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


# ---------------------------------------------------------------------------
# Per-job summary logging (P1-8)
# ---------------------------------------------------------------------------


def summaries_from(caplog) -> list[dict]:
    prefix = worker_main.JOB_SUMMARY_PREFIX
    return [
        json.loads(r.getMessage()[len(prefix):])
        for r in caplog.records
        if r.getMessage().startswith(prefix)
    ]


def test_job_summary_logged_on_success(monkeypatch, worker_db, worker_s3, caplog):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)

    with caplog.at_level(logging.INFO, logger="worker"):
        worker_main.process_job(job_id, receive_count=2)

    summaries = summaries_from(caplog)
    assert len(summaries) == 1
    payload = summaries[0]
    assert payload["clip_job_id"] == job_id
    assert payload["platform"] == "youtube"
    assert payload["requested_duration"] == 10.0
    assert payload["path"] == "copy"
    assert payload["download_seconds"] == 0.5
    assert payload["process_seconds"] == 0.1
    assert payload["output_bytes"] == 1
    assert payload["receive_count"] == 2
    assert payload["outcome"] == "completed"
    assert payload["error_class"] is None
    assert payload["total_seconds"] >= 0


def test_job_summary_logged_on_retryable_failure(
    monkeypatch, worker_db, worker_s3, worker_sqs, caplog
):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )

    with caplog.at_level(logging.INFO, logger="worker"):
        worker_main.process_job(job_id, receive_count=1)

    payload = summaries_from(caplog)[0]
    assert payload["outcome"] == "retry"
    assert payload["error_class"] == "ClipExtractionError"
    assert payload["path"] is None  # failed before a path was chosen


def test_job_summary_logged_on_permanent_failure(monkeypatch, worker_db, worker_s3, caplog):
    job_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Video unavailable", retryable=False),
    )

    with caplog.at_level(logging.INFO, logger="worker"):
        worker_main.process_job(job_id, receive_count=1)

    payload = summaries_from(caplog)[0]
    assert payload["outcome"] == "failed"
    assert payload["error_class"] == "ClipExtractionError"


def test_job_summary_not_logged_for_idempotent_skip(monkeypatch, worker_db, worker_s3, caplog):
    job_id = make_job(worker_db, status=ClipStatus.completed)
    patch_extract(monkeypatch)

    with caplog.at_level(logging.INFO, logger="worker"):
        worker_main.process_job(job_id)

    assert summaries_from(caplog) == []  # skips are not processing attempts


# ---------------------------------------------------------------------------
# Coarse progress phases (P2-8)
# ---------------------------------------------------------------------------

FILL_RENDER_SPEC = {
    "layout": "fill",
    "regions": {"screen": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}},
}


def make_render_job(session_factory) -> str:
    job_id = make_job(session_factory)
    with session_factory() as db:
        db.get(ClipJob, job_id).render_spec = FILL_RENDER_SPEC
        db.commit()
    return job_id


def test_phase_is_downloading_during_passthrough_extraction(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    seen: list[str | None] = []

    def phased_extract(source_url, start, end, output_dir, **kwargs):
        seen.append(get_job(worker_db, job_id).phase)
        return fake_extraction_result(output_dir)

    monkeypatch.setattr(worker_main, "extract_clip", phased_extract)

    worker_main.process_job(job_id)

    assert seen == ["downloading"]
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.phase is None  # cleared on the terminal state


def test_phase_is_rendering_when_render_spec_present(monkeypatch, worker_db, worker_s3):
    job_id = make_render_job(worker_db)
    seen: list[str | None] = []

    def phased_extract(source_url, start, end, output_dir, **kwargs):
        seen.append(get_job(worker_db, job_id).phase)
        return fake_extraction_result(output_dir)

    monkeypatch.setattr(worker_main, "extract_clip", phased_extract)

    worker_main.process_job(job_id)

    assert seen == ["rendering"]
    assert get_job(worker_db, job_id).phase is None


def test_phase_is_uploading_during_s3_upload(monkeypatch, worker_db):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)
    seen: list[str | None] = []

    class PhaseWatchingS3:
        def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
            seen.append(get_job(worker_db, job_id).phase)

    monkeypatch.setattr(worker_main, "s3_client", lambda: PhaseWatchingS3())

    worker_main.process_job(job_id)

    assert seen and all(phase == "uploading" for phase in seen)
    assert get_job(worker_db, job_id).phase is None


def test_phase_cleared_on_retry_and_failure(
    monkeypatch, worker_db, worker_s3, worker_sqs
):
    retry_id = make_job(worker_db)
    patch_extract(
        monkeypatch,
        side_effect=ClipExtractionError("Clip extraction failed, will retry", retryable=True),
    )
    worker_main.process_job(retry_id, receive_count=1)
    assert get_job(worker_db, retry_id).phase is None  # back to queued

    failed_id = make_job(worker_db)
    worker_main.process_job(failed_id, receive_count=worker_main.MAX_RECEIVE_COUNT)
    assert get_job(worker_db, failed_id).phase is None


def test_sweep_clears_phase_on_stale_processing_job(worker_db, fake_sqs):
    job_id = make_job(worker_db, status=ClipStatus.processing, age_seconds=40 * 60)
    with worker_db() as db:
        job = db.get(ClipJob, job_id)
        job.phase = "downloading"
        # Setting phase must not make the row look fresh again (onupdate).
        job.updated_at = datetime.now(timezone.utc) - timedelta(seconds=40 * 60)
        db.commit()

    worker_main.run_reconciliation_sweep()

    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.failed
    assert job.phase is None


# ---------------------------------------------------------------------------
# Thumbnails (P2-7) and delivery headers (P2-3)
# ---------------------------------------------------------------------------


def test_clip_upload_headers(monkeypatch, worker_db, worker_s3):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)

    worker_main.process_job(job_id)

    clip_uploads = [u for u in worker_s3 if u[2].endswith(".mp4")]
    assert len(clip_uploads) == 1
    _, _, key, extra = clip_uploads[0]
    assert key == f"clips/{job_id}.mp4"
    assert extra["ContentType"] == "video/mp4"
    assert extra["CacheControl"] == "public, max-age=31536000, immutable"
    assert extra["ContentDisposition"] == 'attachment; filename="clip.mp4"'


def test_thumbnail_uploaded_and_recorded(monkeypatch, worker_db, worker_s3):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)

    worker_main.process_job(job_id)

    thumb_uploads = [u for u in worker_s3 if u[2].endswith(".jpg")]
    assert len(thumb_uploads) == 1
    _, _, key, extra = thumb_uploads[0]
    assert key == f"clips/{job_id}.jpg"
    assert extra["ContentType"] == "image/jpeg"
    assert extra["CacheControl"] == "public, max-age=31536000, immutable"
    assert "ContentDisposition" not in extra  # thumbnails render inline
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.thumb_s3_key == f"clips/{job_id}.jpg"


def test_thumbnail_generation_failure_never_fails_the_job(
    monkeypatch, worker_db, worker_s3
):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)
    monkeypatch.setattr(worker_main, "generate_thumbnail", lambda *a, **k: None)

    outcome = worker_main.process_job(job_id)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.thumb_s3_key is None
    assert [u for u in worker_s3 if u[2].endswith(".jpg")] == []


def test_thumbnail_upload_failure_never_fails_the_job(monkeypatch, worker_db):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)

    class ThumbHostileS3:
        def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
            if Key.endswith(".jpg"):
                raise RuntimeError("s3 hiccup")

    monkeypatch.setattr(worker_main, "s3_client", lambda: ThumbHostileS3())

    outcome = worker_main.process_job(job_id)

    assert outcome is MessageOutcome.DELETE
    job = get_job(worker_db, job_id)
    assert job.status == ClipStatus.completed
    assert job.thumb_s3_key is None


# ---------------------------------------------------------------------------
# CloudWatch EMF metrics (P2)
# ---------------------------------------------------------------------------


def test_build_emf_payload_envelope_shape():
    summary = {
        "platform": "youtube",
        "outcome": "completed",
        "total_seconds": 12.5,
        "download_seconds": 8.0,
        "process_seconds": 1.5,
        "output_bytes": 4096,
    }

    payload = worker_main.build_emf_payload(summary)

    assert isinstance(payload["_aws"]["Timestamp"], int)
    (directive,) = payload["_aws"]["CloudWatchMetrics"]
    assert directive["Namespace"] == "VidClipper/Jobs"
    assert directive["Dimensions"] == [["Platform"], ["Outcome"]]
    assert directive["Metrics"] == [
        {"Name": "TotalSeconds", "Unit": "Seconds"},
        {"Name": "DownloadSeconds", "Unit": "Seconds"},
        {"Name": "ProcessSeconds", "Unit": "Seconds"},
        {"Name": "OutputBytes", "Unit": "Bytes"},
    ]
    # Dimension and metric values live at the document root.
    assert payload["Platform"] == "youtube"
    assert payload["Outcome"] == "completed"
    assert payload["TotalSeconds"] == 12.5
    assert payload["DownloadSeconds"] == 8.0
    assert payload["ProcessSeconds"] == 1.5
    assert payload["OutputBytes"] == 4096
    # The whole document must serialize to one JSON log line.
    assert json.loads(json.dumps(payload)) == payload


def test_build_emf_payload_skips_missing_metrics():
    summary = {
        "platform": "twitch",
        "outcome": "retry",
        "total_seconds": 3.2,
        "download_seconds": None,  # failed before download finished
        "process_seconds": None,
        "output_bytes": None,
    }

    payload = worker_main.build_emf_payload(summary)

    (directive,) = payload["_aws"]["CloudWatchMetrics"]
    assert directive["Metrics"] == [{"Name": "TotalSeconds", "Unit": "Seconds"}]
    assert payload["TotalSeconds"] == 3.2
    assert "DownloadSeconds" not in payload


def test_build_emf_payload_requires_dimensions():
    assert worker_main.build_emf_payload({"platform": None, "outcome": "x"}) is None
    assert worker_main.build_emf_payload({"platform": "youtube", "outcome": None}) is None


def test_process_job_emits_emf_line_on_stdout(monkeypatch, worker_db, worker_s3, capsys):
    job_id = make_job(worker_db)
    patch_extract(monkeypatch)

    worker_main.process_job(job_id)

    emf_lines = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("{")
    ]
    assert len(emf_lines) == 1
    payload = emf_lines[0]
    assert payload["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "VidClipper/Jobs"
    assert payload["Platform"] == "youtube"
    assert payload["Outcome"] == "completed"


# ---------------------------------------------------------------------------
# libass startup probe
# ---------------------------------------------------------------------------

FILTERS_WITH_ASS = (
    " T.. scale             V->V       Scale the input video size.\n"
    " T.. ass               V->V       Render ASS subtitles onto input video.\n"
)
FILTERS_WITHOUT_ASS = (
    " T.. scale             V->V       Scale the input video size.\n"
    " T.. subtitles         V->V       Render text subtitles onto input video.\n"
)


def test_libass_probe_warns_when_ass_filter_missing(
    monkeypatch, caplog, quiet_libass_probe
):
    monkeypatch.setattr(
        worker_main.clipper,
        "_run_process",
        lambda cmd, timeout, **kw: (0, FILTERS_WITHOUT_ASS, ""),
    )
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()  # the real (unstubbed) probe
    assert any("'ass' filter" in r.getMessage() for r in caplog.records)


def test_libass_probe_quiet_when_ass_filter_present(
    monkeypatch, caplog, quiet_libass_probe
):
    monkeypatch.setattr(
        worker_main.clipper,
        "_run_process",
        lambda cmd, timeout, **kw: (0, FILTERS_WITH_ASS, ""),
    )
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()
    assert caplog.records == []


def test_libass_probe_never_crashes_the_worker(monkeypatch, caplog, quiet_libass_probe):
    def boom(cmd, timeout, **kw):
        raise OSError("no ffmpeg on PATH")

    monkeypatch.setattr(worker_main.clipper, "_run_process", boom)
    with caplog.at_level(logging.WARNING, logger="worker"):
        quiet_libass_probe()  # must not raise
    assert any("probe" in r.getMessage().lower() for r in caplog.records)


def test_run_forever_probes_libass_at_startup(monkeypatch, worker_db):
    calls: list[int] = []
    monkeypatch.setattr(
        worker_main, "warn_if_ass_filter_missing", lambda: calls.append(1)
    )
    drive_worker(monkeypatch, FakeWorkerQueue([]))
    assert calls == [1]
