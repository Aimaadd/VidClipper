"""SQS consumer: pulls clip jobs, extracts sections, uploads results to S3."""

import enum
import json
import logging
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.aws import (
    clip_public_url,
    enqueue_clip_job,
    enqueue_publish_job,
    s3_client,
    sqs_client,
)
from app.connections import ConnectionsError, OAuthTokenUnavailableError, get_access_token
from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    AUTH_PROVIDER_FOR_TARGET,
    ClipJob,
    ClipStatus,
    PlatformConnection,
    PublishJob,
    PublishTarget,
)
from app.rendering import RenderSpec
from worker import clipper
from worker.clipper import ClipExtractionError, extract_clip, generate_thumbnail
from worker.publish import PUBLISHERS, PublishError, PublishRequest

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

# CloudWatch Embedded Metric Format (P2): the JOB_SUMMARY numeric fields are
# also emitted as one EMF JSON line so CloudWatch extracts real metrics from
# the logs — no boto3 PutMetricData calls from the hot path.
EMF_NAMESPACE = "VidClipper/Jobs"
# EMF metric name -> (summary key, CloudWatch unit).
_EMF_METRICS: tuple[tuple[str, str, str], ...] = (
    ("TotalSeconds", "total_seconds", "Seconds"),
    ("DownloadSeconds", "download_seconds", "Seconds"),
    ("ProcessSeconds", "process_seconds", "Seconds"),
    ("OutputBytes", "output_bytes", "Bytes"),
)

# Delivery headers (P2-3): clips and thumbnails are content-addressed by job
# id and never rewritten, so let CloudFront/browsers cache them forever. The
# attachment disposition makes "Download MP4" actually download — the HTML
# `download` attribute is ignored cross-origin. Inline <video> playback is
# driven by the element, not the disposition, and is unaffected.
CACHE_CONTROL_IMMUTABLE = "public, max-age=31536000, immutable"
CLIP_CONTENT_DISPOSITION = 'attachment; filename="clip.mp4"'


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
            # Coarse progress (P2-8) only exists while a worker owns the job.
            clip.phase = None
            if status == ClipStatus.failed:
                clip.completed_at = datetime.now(timezone.utc)
            db.commit()


def _set_job_phase(clip_job_id: str, phase: str | None) -> None:
    """Update the coarse progress phase (P2-8); best-effort, never raises."""
    try:
        with SessionLocal() as db:
            clip = db.get(ClipJob, clip_job_id)
            if clip is not None:
                clip.phase = phase
                db.commit()
    except Exception:
        logger.warning("Could not update phase for %s", clip_job_id, exc_info=True)


def build_emf_payload(summary: dict) -> dict | None:
    """JOB_SUMMARY numeric fields as one CloudWatch EMF document (P2).

    Pure formatting — the returned dict serializes to a single JSON log line
    with the _aws/CloudWatchMetrics envelope; CloudWatch Logs extracts the
    metrics (namespace VidClipper/Jobs, dimensions Platform and Outcome).
    Returns None when the summary lacks dimension values or any numbers.
    """
    platform = summary.get("platform")
    outcome = summary.get("outcome")
    if not platform or not outcome:
        return None
    metrics = []
    values: dict[str, float | int] = {}
    for metric_name, summary_key, unit in _EMF_METRICS:
        value = summary.get(summary_key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            metrics.append({"Name": metric_name, "Unit": unit})
            values[metric_name] = value
    if not metrics:
        return None
    return {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": EMF_NAMESPACE,
                    "Dimensions": [["Platform"], ["Outcome"]],
                    "Metrics": metrics,
                }
            ],
        },
        "Platform": platform,
        "Outcome": outcome,
        **values,
    }


def _emit_emf(summary: dict) -> None:
    """Print the EMF document as its own stdout line: the CloudWatch agent
    only extracts metrics from log events that are pure JSON, so it must not
    go through the human-formatted logger."""
    try:
        payload = build_emf_payload(summary)
        if payload is not None:
            print(json.dumps(payload), flush=True)
    except Exception:
        logger.warning("Failed to emit EMF metrics line", exc_info=True)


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
        # Coarse progress (P2-8): a render_spec means most of the wall time
        # is the vertical render; a passthrough job is dominated by download.
        clip.phase = "rendering" if clip.render_spec is not None else "downloading"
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
                    source_url,
                    start,
                    end,
                    Path(tmp),
                    render_spec=render_spec,
                    platform=platform,
                )
                summary["path"] = result.mode
                summary["transcribed"] = result.transcribed
                summary["transcribe_seconds"] = result.transcribe_seconds
                summary["download_seconds"] = round(result.download_seconds, 3)
                summary["process_seconds"] = round(result.process_seconds, 3)
                summary["output_bytes"] = result.output_bytes
                # Best-effort poster frame (P2-7): None on failure, never
                # fails the job.
                thumb_path = generate_thumbnail(result.output, Path(tmp))
                _set_job_phase(clip_job_id, "uploading")
                s3_key = f"clips/{clip_job_id}.mp4"
                s3_client().upload_file(
                    str(result.output),
                    settings.s3_bucket,
                    s3_key,
                    ExtraArgs={
                        "ContentType": "video/mp4",
                        "CacheControl": CACHE_CONTROL_IMMUTABLE,
                        "ContentDisposition": CLIP_CONTENT_DISPOSITION,
                    },
                )
                thumb_s3_key = None
                if thumb_path is not None:
                    thumb_s3_key = f"clips/{clip_job_id}.jpg"
                    try:
                        s3_client().upload_file(
                            str(thumb_path),
                            settings.s3_bucket,
                            thumb_s3_key,
                            ExtraArgs={
                                "ContentType": "image/jpeg",
                                "CacheControl": CACHE_CONTROL_IMMUTABLE,
                            },
                        )
                    except Exception:
                        logger.warning(
                            "Thumbnail upload failed for %s; continuing without one",
                            clip_job_id,
                            exc_info=True,
                        )
                        thumb_s3_key = None
        except ClipExtractionError as exc:
            summary["error_class"] = type(exc).__name__
            # A retry is scheduled either by resend (DELETE) or, if the
            # resend fails, by retaining the message — both are "retry".
            summary["outcome"] = (
                "retry"
                if exc.retryable and receive_count < MAX_RECEIVE_COUNT
                else "failed"
            )
            return _handle_extraction_failure(clip_job_id, exc, receive_count)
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
                clip.thumb_s3_key = thumb_s3_key
                clip.phase = None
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
        _emit_emf(summary)


def _resend_for_retry(body: dict) -> bool:
    """Queue-age alarm fix: on a retryable failure below the attempt cap, a
    FRESH message (explicit ``attempt`` counter in the body) is sent and the
    old one deleted, instead of retaining the old message — a retained
    message ages invisibly for up to the 900s visibility timeout and trips
    the ApproximateAgeOfOldestMessage alarm.

    Returns False when the send fails; the caller then falls back to
    retaining the original message (at-least-once is preserved either way).
    """
    settings = get_settings()
    # Backoff between attempts: without a delay the fresh message is picked
    # up immediately and all retries burn back-to-back against the same
    # transient condition (403/429/CDN blip). Delayed messages are invisible
    # to ApproximateAgeOfOldestMessage, so the alarm fix is preserved.
    attempt = int(body.get("attempt", 1))
    delay = min(60 * attempt, 900)
    try:
        sqs_client().send_message(
            QueueUrl=settings.sqs_queue_url,
            MessageBody=json.dumps(body),
            DelaySeconds=delay,
        )
    except Exception:
        logger.exception(
            "Retry resend failed for %s; retaining the original message", body
        )
        return False
    return True


def _handle_extraction_failure(
    clip_job_id: str, exc: ClipExtractionError, attempt: int
) -> MessageOutcome:
    logger.error(
        "Clip job %s failed (retryable=%s, attempt %d/%d): %s\nstderr tail:\n%s",
        clip_job_id,
        exc.retryable,
        attempt,
        MAX_RECEIVE_COUNT,
        exc,
        exc.stderr_tail,
    )
    if exc.retryable and attempt < MAX_RECEIVE_COUNT:
        # Back to queued; resend a fresh message carrying attempt+1 and
        # delete the old one (see _resend_for_retry).
        _set_job_state(clip_job_id, ClipStatus.queued, str(exc))
        if _resend_for_retry({"clip_job_id": clip_job_id, "attempt": attempt + 1}):
            return MessageOutcome.DELETE
        return MessageOutcome.RETAIN
    _set_job_state(clip_job_id, ClipStatus.failed, str(exc))
    return MessageOutcome.DELETE


# ---- Publishing ----


def _set_publish_state(
    publish_job_id: str,
    status: ClipStatus,
    error: str | None,
    external_url: str | None = None,
    external_id: str | None = None,
) -> None:
    with SessionLocal() as db:
        job = db.get(PublishJob, publish_job_id)
        if job is None:
            return
        job.status = status
        job.error = error
        if external_url is not None:
            job.external_url = external_url
        if external_id is not None:
            job.external_id = external_id
        if status in (ClipStatus.completed, ClipStatus.failed):
            job.completed_at = datetime.now(timezone.utc)
        db.commit()


def _handle_publish_failure(
    publish_job_id: str, exc: PublishError, attempt: int
) -> MessageOutcome:
    logger.error(
        "Publish job %s failed (retryable=%s, attempt %d/%d): %s",
        publish_job_id,
        exc.retryable,
        attempt,
        MAX_RECEIVE_COUNT,
        exc,
    )
    if exc.retryable and attempt < MAX_RECEIVE_COUNT:
        _set_publish_state(publish_job_id, ClipStatus.queued, exc.user_message)
        if _resend_for_retry(
            {"kind": "publish", "publish_job_id": publish_job_id, "attempt": attempt + 1}
        ):
            return MessageOutcome.DELETE
        return MessageOutcome.RETAIN
    _set_publish_state(publish_job_id, ClipStatus.failed, exc.user_message)
    return MessageOutcome.DELETE


def _resolve_publish_token(job: PublishJob, auth_user_id: str, db) -> tuple[str, str | None]:
    """Return (access_token, account_id) for the target, or raise PublishError."""
    if job.target == PublishTarget.instagram:
        conn = db.scalar(
            select(PlatformConnection).where(
                PlatformConnection.user_id == job.user_id,
                PlatformConnection.platform == "instagram",
            )
        )
        if conn is None:
            raise PublishError(
                "no instagram connection",
                retryable=False,
                user_message="Reconnect your Instagram account to publish",
            )
        return conn.access_token, conn.external_account_id

    provider = AUTH_PROVIDER_FOR_TARGET[job.target]
    try:
        return get_access_token(db, auth_user_id, provider), None
    except OAuthTokenUnavailableError as exc:
        raise PublishError(
            str(exc),
            retryable=False,
            user_message=f"Reconnect your {job.target.value} account to publish",
        ) from exc
    except ConnectionsError as exc:  # transient network / provider issue
        raise PublishError(str(exc), retryable=True, user_message="Publishing failed") from exc


def process_publish_job(publish_job_id: str, receive_count: int = 1) -> MessageOutcome:
    settings = get_settings()
    with SessionLocal() as db:
        job = db.get(PublishJob, publish_job_id)
        if job is None:
            logger.warning("Publish job %s not found, skipping", publish_job_id)
            return MessageOutcome.DELETE
        if job.status == ClipStatus.completed:
            return MessageOutcome.DELETE
        if (
            job.status == ClipStatus.processing
            and _age_seconds(job.updated_at) < PROCESSING_OWNERSHIP_SECONDS
        ):
            return MessageOutcome.RETAIN

        clip = db.get(ClipJob, job.clip_id)
        if clip is None or clip.s3_key is None:
            _set_publish_state(publish_job_id, ClipStatus.failed, "Clip is unavailable")
            return MessageOutcome.DELETE

        job.status = ClipStatus.processing
        job.error = None
        if job.processing_started_at is None:
            job.processing_started_at = datetime.now(timezone.utc)
        db.commit()

        target = job.target
        title = job.title or (clip.video.title or "VidClipper clip")
        caption = job.caption or ""
        privacy = job.privacy or "private"
        auth_user_id = job.user.auth_user_id
        s3_key = clip.s3_key
        public_url = clip_public_url(s3_key)
        try:
            access_token, account_id = _resolve_publish_token(job, auth_user_id, db)
        except PublishError as exc:
            return _handle_publish_failure(publish_job_id, exc, receive_count)

    summary = {
        "publish_job_id": publish_job_id,
        "target": target.value,
        "receive_count": receive_count,
        "outcome": None,
        "error_class": None,
    }
    try:
        try:
            with tempfile.TemporaryDirectory(prefix="vidclipper-pub-") as tmp:
                local_path = None
                # Instagram pulls the video from the public URL; every other
                # target uploads the bytes, so fetch them locally first.
                if target != PublishTarget.instagram:
                    local_path = Path(tmp) / "clip.mp4"
                    s3_client().download_file(settings.s3_bucket, s3_key, str(local_path))
                req = PublishRequest(
                    clip_local_path=local_path,
                    clip_public_url=public_url,
                    title=title,
                    caption=caption,
                    privacy=privacy,
                    access_token=access_token,
                    account_id=account_id,
                )
                result = PUBLISHERS[target](req)
        except PublishError as exc:
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = (
                "retry"
                if exc.retryable and receive_count < MAX_RECEIVE_COUNT
                else "failed"
            )
            return _handle_publish_failure(publish_job_id, exc, receive_count)
        except Exception as exc:
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = "crashed"
            raise

        _set_publish_state(
            publish_job_id,
            ClipStatus.completed,
            None,
            external_url=result.external_url,
            external_id=result.external_id,
        )
        summary["outcome"] = "completed"
        logger.info("Publish job %s completed -> %s", publish_job_id, result.external_url)
        return MessageOutcome.DELETE
    finally:
        logger.info("%s%s", "PUBLISH_SUMMARY ", json.dumps(summary))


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
            job.phase = None
            job.completed_at = now
            logger.warning("Sweep: failed stale processing job %s", job.id)

        # Same terminal-state guarantee for publish jobs.
        stale_pub_queued = (
            db.execute(
                select(PublishJob).where(
                    PublishJob.status == ClipStatus.queued,
                    PublishJob.updated_at < now - timedelta(seconds=STALE_QUEUED_SECONDS),
                )
            )
            .scalars()
            .all()
        )
        for job in stale_pub_queued:
            enqueue_publish_job(job.id)
            job.updated_at = now
            logger.warning("Sweep: re-enqueued stale queued publish job %s", job.id)

        stale_pub_processing = (
            db.execute(
                select(PublishJob).where(
                    PublishJob.status == ClipStatus.processing,
                    PublishJob.updated_at < now - timedelta(seconds=STALE_PROCESSING_SECONDS),
                )
            )
            .scalars()
            .all()
        )
        for job in stale_pub_processing:
            job.status = ClipStatus.failed
            job.error = "Publishing timed out"
            job.completed_at = now
            logger.warning("Sweep: failed stale processing publish job %s", job.id)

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


def warn_if_ass_filter_missing() -> None:
    """Startup probe: captioned vertical renders burn subtitles through
    ffmpeg's `ass` filter (libass). A build without it fails every captioned
    job at render time — warn loudly at startup instead. Never crashes."""
    try:
        returncode, stdout, _ = clipper._run_process(
            ["ffmpeg", "-hide_banner", "-filters"], timeout=30
        )
    except Exception:
        logger.warning(
            "Could not probe ffmpeg filters for libass support", exc_info=True
        )
        return
    # Filter listing lines look like " T.. ass   V->V   Render ASS subtitles".
    if returncode != 0 or not re.search(r"^\s*\S+\s+ass\s+", stdout, re.MULTILINE):
        logger.warning(
            "ffmpeg is missing the 'ass' filter (libass): caption burn-in "
            "will fail for every captioned render"
        )


def run_forever() -> None:
    settings = get_settings()
    sqs = sqs_client()
    warn_if_ass_filter_missing()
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
                # Retry resends carry an explicit attempt counter in the body
                # (each resend is a fresh message, so its receive count
                # restarts at 1); messages predating the counter fall back to
                # ApproximateReceiveCount.
                receive_count = int(
                    message.get("Attributes", {}).get("ApproximateReceiveCount", "1")
                )
                attempt = int(body.get("attempt", receive_count))
                # Messages without a "kind" are clip jobs (predate the
                # discriminator); "publish" routes to the platform dispatcher.
                if body.get("kind") == "publish":
                    outcome = process_publish_job(body["publish_job_id"], attempt)
                else:
                    outcome = process_job(body["clip_job_id"], attempt)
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
