"""SQS consumer: pulls clip jobs, extracts sections, uploads results to S3."""

import enum
import json
import logging
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.aws import enqueue_clip_job, s3_client, sqs_client
from app.config import get_settings
from app.db import SessionLocal
from app.models import ClipJob, ClipStatus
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


class MessageOutcome(enum.Enum):
    """What run_forever should do with the SQS message after process_job."""

    DELETE = "delete"
    RETAIN = "retain"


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
        db.commit()
        source_url = clip.video.source_url
        start, end = clip.start_seconds, clip.end_seconds

    try:
        with tempfile.TemporaryDirectory(prefix="vidclipper-") as tmp:
            output = extract_clip(source_url, start, end, Path(tmp))
            s3_key = f"clips/{clip_job_id}.mp4"
            s3_client().upload_file(
                str(output),
                settings.s3_bucket,
                s3_key,
                ExtraArgs={"ContentType": "video/mp4"},
            )
    except ClipExtractionError as exc:
        return _handle_extraction_failure(clip_job_id, exc, receive_count)

    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is not None:
            clip.status = ClipStatus.completed
            clip.s3_key = s3_key
            db.commit()
    logger.info("Clip job %s completed -> s3://%s/%s", clip_job_id, settings.s3_bucket, s3_key)
    return MessageOutcome.DELETE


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
    while True:
        last_sweep = _maybe_sweep(last_sweep)
        resp = sqs.receive_message(
            QueueUrl=settings.sqs_queue_url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=WAIT_TIME_SECONDS,
            AttributeNames=["ApproximateReceiveCount"],
        )
        for message in resp.get("Messages", []):
            try:
                body = json.loads(message["Body"])
                receive_count = int(
                    message.get("Attributes", {}).get("ApproximateReceiveCount", "1")
                )
                outcome = process_job(body["clip_job_id"], receive_count)
            except Exception:
                logger.exception("Unexpected error processing message; leaving for retry/DLQ")
                continue
            if outcome is MessageOutcome.DELETE:
                sqs.delete_message(
                    QueueUrl=settings.sqs_queue_url,
                    ReceiptHandle=message["ReceiptHandle"],
                )


if __name__ == "__main__":
    run_forever()
