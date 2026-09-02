"""SQS consumer: pulls clip jobs, extracts sections, uploads results to S3."""

import enum
import json
import logging
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.aws import enqueue_clip_job, s3_client, sqs_client
from app.config import get_settings
from app.db import SessionLocal
from app.models import ClipJob, ClipStatus
from app.rendering import RenderSpec
from worker.clipper import ClipExtractionError, extract_clip

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("worker")

WAIT_TIME_SECONDS = 20

# Mirrors the queue redrive policy (maxReceiveCount=3 in infra/terraform/sqs.tf
# and infra/localstack-init.sh): a retryable failure on the final delivery is
# marked failed instead of waiting for a redelivery that lands in the DLQ.
MAX_RECEIVE_COUNT = 3

# A `processing` job whose updated_at is fresher than this is assumed to be
# owned by another live worker; the message is left alone so the visibility
# timeout (900s) redelivers it later if that worker dies.
PROCESSING_OWNERSHIP_SECONDS = 15 * 60

# Reconciliation sweep (P0-5): runs in the poll loop at most this often.
SWEEP_INTERVAL_SECONDS = 60
# `queued` jobs untouched this long have likely lost their SQS message
# (enqueue failed after commit) — re-enqueue them.
STALE_QUEUED_SECONDS = 10 * 60
# `processing` jobs untouched this long are dead (worker crash, DLQ'd
# message) — fail them so the frontend stops polling.
STALE_PROCESSING_SECONDS = 30 * 60

# P1-9 visibility heartbeat: worst-case jobs (600s extraction + fallback
# re-encode + upload) can exceed the queue's 900s visibility timeout, which
# would hand the same message to a second worker mid-job. While a job runs,
# re-extend visibility to the full window every HEARTBEAT_INTERVAL_SECONDS.
# Requires the worker IAM role to allow sqs:ChangeMessageVisibility.
VISIBILITY_TIMEOUT_SECONDS = 900
HEARTBEAT_INTERVAL_SECONDS = 300

# P1-4: an SQS outage must not crash-loop the worker; back off exponentially
# between failed receive calls.
RECEIVE_BACKOFF_INITIAL_SECONDS = 1.0
RECEIVE_BACKOFF_MAX_SECONDS = 60.0

# Stable grep-able prefix for the one-line-per-job structured summary (P1-8).
JOB_SUMMARY_PREFIX = "JOB_SUMMARY "


class MessageOutcome(enum.Enum):
    """What run_forever should do with the SQS message after process_job."""

    DELETE = "delete"
    RETAIN = "retain"


class VisibilityHeartbeat:
    """Extends an in-flight message's visibility while its job runs (P1-9).

    A daemon thread calls ChangeMessageVisibility every ``interval_seconds``
    until stop() is called. Any error (message already deleted, visibility
    expired, transient SQS failure) stops the heartbeat quietly — the message
    then just falls back to normal visibility-timeout semantics.
    """

    def __init__(
        self,
        sqs,
        queue_url: str,
        receipt_handle: str,
        interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS,
        visibility_timeout: int = VISIBILITY_TIMEOUT_SECONDS,
    ):
        self._sqs = sqs
        self._queue_url = queue_url
        self._receipt_handle = receipt_handle
        self._interval = interval_seconds
        self._visibility_timeout = visibility_timeout
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="visibility-heartbeat", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                self._sqs.change_message_visibility(
                    QueueUrl=self._queue_url,
                    ReceiptHandle=self._receipt_handle,
                    VisibilityTimeout=self._visibility_timeout,
                )
            except Exception:
                logger.warning(
                    "Visibility heartbeat failed (message may already be deleted); stopping",
                    exc_info=True,
                )
                return
            logger.debug("Extended message visibility by %ss", self._visibility_timeout)


def _age_seconds(dt: datetime) -> float:
    # SQLite returns naive datetimes; all timestamps are written as UTC.
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def _set_job_state(clip_job_id: str, status: ClipStatus, error: str | None) -> None:
    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is not None:
            clip.status = status
            clip.error = error
            if status == ClipStatus.failed:
                clip.completed_at = datetime.now(timezone.utc)
            db.commit()


def process_job(clip_job_id: str, receive_count: int = 1) -> MessageOutcome:
    settings = get_settings()
    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is None:
            logger.warning("Clip job %s not found, skipping", clip_job_id)
            return MessageOutcome.DELETE
        if clip.status == ClipStatus.completed:
            logger.info("Clip job %s already completed, skipping", clip_job_id)
            return MessageOutcome.DELETE
        if (
            clip.status == ClipStatus.processing
            and _age_seconds(clip.updated_at) < PROCESSING_OWNERSHIP_SECONDS
        ):
            logger.info(
                "Clip job %s is being processed by another worker, leaving message",
                clip_job_id,
            )
            return MessageOutcome.RETAIN

        clip.status = ClipStatus.processing
        clip.error = None
        if clip.processing_started_at is None:
            clip.processing_started_at = datetime.now(timezone.utc)
        db.commit()
        source_url = clip.video.source_url
        platform = clip.video.platform.value
        start, end = clip.start_seconds, clip.end_seconds
        # Null render_spec => original passthrough (copy-first). A present
        # spec was validated by the API against the shared contract; a row
        # that no longer validates raises here and follows the unexpected-
        # error path (message retained, then DLQ via redrive).
        render_spec = (
            RenderSpec.model_validate(clip.render_spec)
            if clip.render_spec is not None
            else None
        )

    # One structured line per processed job (P1-8), grep-able via the stable
    # JOB_SUMMARY prefix. Emitted for every outcome of an actual processing
    # attempt (completed / retry / failed / crashed) — idempotency skips above
    # are not attempts and log their own lines.
    summary: dict = {
        "clip_job_id": clip_job_id,
        "platform": platform,
        "requested_duration": round(end - start, 3),
        "path": None,
        "layout": render_spec.layout.value if render_spec else None,
        "captions": render_spec.captions.enabled if render_spec else False,
        "transcribed": None,
        "transcribe_seconds": None,
        "download_seconds": None,
        "process_seconds": None,
        "total_seconds": None,
        "output_bytes": None,
        "receive_count": receive_count,
        "outcome": None,
        "error_class": None,
    }
    job_started = time.monotonic()
    try:
        try:
            with tempfile.TemporaryDirectory(prefix="vidclipper-") as tmp:
                result = extract_clip(
                    source_url, start, end, Path(tmp), render_spec=render_spec
                )
                summary["path"] = result.mode
                summary["transcribed"] = result.transcribed
                summary["transcribe_seconds"] = result.transcribe_seconds
                summary["download_seconds"] = round(result.download_seconds, 3)
                summary["process_seconds"] = round(result.process_seconds, 3)
                summary["output_bytes"] = result.output_bytes
                s3_key = f"clips/{clip_job_id}.mp4"
                s3_client().upload_file(
                    str(result.output),
                    settings.s3_bucket,
                    s3_key,
                    ExtraArgs={"ContentType": "video/mp4"},
                )
        except ClipExtractionError as exc:
            summary["error_class"] = type(exc).__name__
            outcome = _handle_extraction_failure(clip_job_id, exc, receive_count)
            summary["outcome"] = "retry" if outcome is MessageOutcome.RETAIN else "failed"
            return outcome
        except Exception as exc:
            # Unexpected (S3, DB, bug): recorded in the summary, then
            # propagated so run_forever leaves the message for redrive/DLQ.
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = "crashed"
            raise

        with SessionLocal() as db:
            clip = db.get(ClipJob, clip_job_id)
            if clip is not None:
                clip.status = ClipStatus.completed
                clip.s3_key = s3_key
                clip.completed_at = datetime.now(timezone.utc)
                db.commit()
        summary["outcome"] = "completed"
        logger.info(
            "Clip job %s completed -> s3://%s/%s", clip_job_id, settings.s3_bucket, s3_key
        )
        return MessageOutcome.DELETE
    finally:
        summary["total_seconds"] = round(time.monotonic() - job_started, 3)
        logger.info("%s%s", JOB_SUMMARY_PREFIX, json.dumps(summary))


def _handle_extraction_failure(
    clip_job_id: str, exc: ClipExtractionError, receive_count: int
) -> MessageOutcome:
    logger.error(
        "Clip job %s failed (retryable=%s, attempt %d/%d): %s\nstderr tail:\n%s",
        clip_job_id,
        exc.retryable,
        receive_count,
        MAX_RECEIVE_COUNT,
        exc,
        exc.stderr_tail,
    )
    if exc.retryable and receive_count < MAX_RECEIVE_COUNT:
        # Back to queued and keep the message: the visibility timeout will
        # redeliver it with a higher ApproximateReceiveCount.
        _set_job_state(clip_job_id, ClipStatus.queued, str(exc))
        return MessageOutcome.RETAIN
    _set_job_state(clip_job_id, ClipStatus.failed, str(exc))
    return MessageOutcome.DELETE


def run_reconciliation_sweep() -> None:
    """Recover stranded jobs (P0-5).

    - `queued` jobs untouched for STALE_QUEUED_SECONDS lost their message
      (e.g. enqueue failed after the API committed) -> re-enqueue.
    - `processing` jobs untouched for STALE_PROCESSING_SECONDS are dead
      (worker crash, DLQ'd message) -> fail so clients stop polling.
    """
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        stale_queued = (
            db.execute(
                select(ClipJob).where(
                    ClipJob.status == ClipStatus.queued,
                    ClipJob.updated_at < now - timedelta(seconds=STALE_QUEUED_SECONDS),
                )
            )
            .scalars()
            .all()
        )
        for job in stale_queued:
            enqueue_clip_job(job.id)
            job.updated_at = now
            logger.warning("Sweep: re-enqueued stale queued job %s", job.id)

        stale_processing = (
            db.execute(
                select(ClipJob).where(
                    ClipJob.status == ClipStatus.processing,
                    ClipJob.updated_at < now - timedelta(seconds=STALE_PROCESSING_SECONDS),
                )
            )
            .scalars()
            .all()
        )
        for job in stale_processing:
            job.status = ClipStatus.failed
            job.error = "Processing timed out"
            job.completed_at = now
            logger.warning("Sweep: failed stale processing job %s", job.id)

        db.commit()


def _maybe_sweep(last_sweep_monotonic: float | None) -> float:
    now = time.monotonic()
    if last_sweep_monotonic is not None and now - last_sweep_monotonic < SWEEP_INTERVAL_SECONDS:
        return last_sweep_monotonic
    try:
        run_reconciliation_sweep()
    except Exception:
        logger.exception("Reconciliation sweep failed; continuing")
    return now


def run_forever() -> None:
    settings = get_settings()
    sqs = sqs_client()
    logger.info("Worker started, polling %s", settings.sqs_queue_url)
    last_sweep: float | None = None
    receive_backoff = RECEIVE_BACKOFF_INITIAL_SECONDS
    while True:
        last_sweep = _maybe_sweep(last_sweep)
        try:
            resp = sqs.receive_message(
                QueueUrl=settings.sqs_queue_url,
                MaxNumberOfMessages=1,
                WaitTimeSeconds=WAIT_TIME_SECONDS,
                AttributeNames=["ApproximateReceiveCount"],
            )
        except Exception:
            # SQS outage / credential hiccup: back off instead of crash-looping.
            logger.exception("SQS receive failed; retrying in %.0fs", receive_backoff)
            time.sleep(receive_backoff)
            receive_backoff = min(receive_backoff * 2, RECEIVE_BACKOFF_MAX_SECONDS)
            continue
        receive_backoff = RECEIVE_BACKOFF_INITIAL_SECONDS
        for message in resp.get("Messages", []):
            heartbeat = VisibilityHeartbeat(
                sqs,
                settings.sqs_queue_url,
                message["ReceiptHandle"],
                interval_seconds=HEARTBEAT_INTERVAL_SECONDS,
            )
            heartbeat.start()
            try:
                body = json.loads(message["Body"])
                receive_count = int(
                    message.get("Attributes", {}).get("ApproximateReceiveCount", "1")
                )
                outcome = process_job(body["clip_job_id"], receive_count)
            except Exception:
                logger.exception("Unexpected error processing message; leaving for retry/DLQ")
                continue
            finally:
                heartbeat.stop()
            if outcome is MessageOutcome.DELETE:
                sqs.delete_message(
                    QueueUrl=settings.sqs_queue_url,
                    ReceiptHandle=message["ReceiptHandle"],
                )


if __name__ == "__main__":
    run_forever()
