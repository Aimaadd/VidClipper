"""Worker: runs queued clip and publish jobs.

The queue is the job tables themselves. A `queued` row whose available_at
has passed is claimed with SELECT ... FOR UPDATE SKIP LOCKED (so two workers
never take the same job), flipped to `processing`, and run:

- Retryable failures go back to `queued` with a growing delay, up to
  MAX_ATTEMPTS; permanent failures (and the last attempt) mark it `failed`.
- While a job runs, a heartbeat refreshes its updated_at. A `processing`
  job whose heartbeat stopped (worker killed mid-job) is put back in the
  queue by the sweep, or failed once it is out of attempts.
"""

import json
import logging
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import or_, select

from app import storage
from app.config import get_settings
from app.connections import ConnectionsError, OAuthTokenUnavailableError, get_access_token
from app.db import SessionLocal
from app.models import ClipJob, ClipStatus, PublishJob, PublishTarget
from app.rendering import RenderSpec
from worker import clipper
from worker.clipper import ClipExtractionError, extract_clip, generate_thumbnail
from worker.publish import PUBLISHERS, PublishError, PublishRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("worker")

MAX_ATTEMPTS = 3
# Idle wait between queue polls.
POLL_INTERVAL_SECONDS = 1.0
HEARTBEAT_INTERVAL_SECONDS = 60
# Several missed heartbeats: the job's worker is gone.
STALE_PROCESSING_SECONDS = 5 * 60
SWEEP_INTERVAL_SECONDS = 60
# Back off after a database error instead of crash-looping.
ERROR_BACKOFF_INITIAL_SECONDS = 1.0
ERROR_BACKOFF_MAX_SECONDS = 60.0

# Stable grep-able prefix for the one-line-per-job structured summary.
JOB_SUMMARY_PREFIX = "JOB_SUMMARY "

JobModel = type[ClipJob] | type[PublishJob]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def retry_delay(attempt: int) -> timedelta:
    """Wait before retry number `attempt`, so a transient condition (403,
    429, CDN blip) gets time to clear instead of burning every attempt."""
    return timedelta(seconds=min(60 * attempt, 900))


# ---- Queue ----


def claim_next_job() -> tuple[str, str] | None:
    """Claim the oldest runnable job: ("clip" | "publish", id), or None."""
    now = _now()
    with SessionLocal() as db:
        for kind, model in (("clip", ClipJob), ("publish", PublishJob)):
            job = db.scalar(
                select(model)
                .where(
                    model.status == ClipStatus.queued,
                    or_(model.available_at.is_(None), model.available_at <= now),
                )
                .order_by(model.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                continue
            job.status = ClipStatus.processing
            job.attempts += 1
            job.error = None
            job.available_at = None
            if job.processing_started_at is None:
                job.processing_started_at = now
            db.commit()
            return kind, job.id
    return None


def _finish_attempt(
    model: JobModel, job_id: str, *, retryable: bool, error: str
) -> str:
    """Requeue with backoff or fail the job; returns "retry" or "failed"."""
    with SessionLocal() as db:
        job = db.get(model, job_id)
        if job is None:
            return "failed"
        if model is ClipJob:
            job.phase = None
        job.error = error
        if retryable and job.attempts < MAX_ATTEMPTS:
            job.status = ClipStatus.queued
            job.available_at = _now() + retry_delay(job.attempts)
            outcome = "retry"
        else:
            job.status = ClipStatus.failed
            job.completed_at = _now()
            outcome = "failed"
        db.commit()
        return outcome


class Heartbeat:
    """Refreshes a running job's updated_at so the sweep knows it is alive.
    Errors are logged and ignored: a missed beat only matters if the worker
    is really gone."""

    def __init__(
        self, model: JobModel, job_id: str, interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS
    ):
        self._model = model
        self._job_id = job_id
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="job-heartbeat", daemon=True)

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                with SessionLocal() as db:
                    job = db.get(self._model, self._job_id)
                    if job is None or job.status != ClipStatus.processing:
                        return
                    job.updated_at = _now()
                    db.commit()
            except Exception:
                logger.warning("Heartbeat failed for %s", self._job_id, exc_info=True)


# ---- Clip jobs ----


def _set_job_phase(clip_job_id: str, phase: str | None) -> None:
    """Update the coarse progress phase; best-effort, never raises."""
    try:
        with SessionLocal() as db:
            clip = db.get(ClipJob, clip_job_id)
            if clip is not None:
                clip.phase = phase
                db.commit()
    except Exception:
        logger.warning("Could not update phase for %s", clip_job_id, exc_info=True)


def process_job(clip_job_id: str) -> None:
    """Run one claimed clip job to a terminal state or a scheduled retry."""
    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is None:
            logger.warning("Clip job %s not found, skipping", clip_job_id)
            return
        # A render_spec means most of the wall time is the vertical render;
        # a passthrough job is dominated by the download.
        clip.phase = "rendering" if clip.render_spec is not None else "downloading"
        db.commit()
        source_url = clip.video.source_url
        platform = clip.video.platform.value
        start, end = clip.start_seconds, clip.end_seconds
        attempt = clip.attempts
        # Null render_spec => original passthrough (copy-first).
        render_spec = (
            RenderSpec.model_validate(clip.render_spec)
            if clip.render_spec is not None
            else None
        )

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
        "attempt": attempt,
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
                media_key = storage.clip_key(clip_job_id)
                storage.save(result.output, media_key)
                # Best-effort poster frame: never fails the job.
                thumb_key = None
                thumb_path = generate_thumbnail(result.output, Path(tmp))
                if thumb_path is not None:
                    try:
                        thumb_key = storage.thumb_key(clip_job_id)
                        storage.save(thumb_path, thumb_key)
                    except Exception:
                        logger.warning(
                            "Saving thumbnail failed for %s; continuing without one",
                            clip_job_id,
                            exc_info=True,
                        )
                        thumb_key = None
        except ClipExtractionError as exc:
            logger.error(
                "Clip job %s failed (retryable=%s, attempt %d/%d): %s\nstderr tail:\n%s",
                clip_job_id,
                exc.retryable,
                attempt,
                MAX_ATTEMPTS,
                exc,
                exc.stderr_tail,
            )
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = _finish_attempt(
                ClipJob, clip_job_id, retryable=exc.retryable, error=str(exc)
            )
            return
        except Exception as exc:
            logger.exception("Clip job %s crashed (attempt %d/%d)", clip_job_id, attempt, MAX_ATTEMPTS)
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = _finish_attempt(
                ClipJob, clip_job_id, retryable=True, error="Clip processing failed"
            )
            return

        with SessionLocal() as db:
            clip = db.get(ClipJob, clip_job_id)
            if clip is not None:
                clip.status = ClipStatus.completed
                clip.media_key = media_key
                clip.thumb_key = thumb_key
                clip.phase = None
                clip.error = None
                clip.completed_at = _now()
                db.commit()
        summary["outcome"] = "completed"
        logger.info("Clip job %s completed -> %s", clip_job_id, media_key)
    finally:
        summary["total_seconds"] = round(time.monotonic() - job_started, 3)
        logger.info("%s%s", JOB_SUMMARY_PREFIX, json.dumps(summary))


# ---- Publish jobs ----


def _resolve_publish_token(job: PublishJob, db) -> tuple[str, str | None]:
    """Return (access_token, account_id) for the target, or raise PublishError."""
    try:
        return get_access_token(db, job.target)
    except OAuthTokenUnavailableError as exc:
        raise PublishError(
            str(exc),
            retryable=False,
            user_message=f"Reconnect your {job.target.value} account to publish",
        ) from exc
    except ConnectionsError as exc:  # transient network / provider issue
        raise PublishError(str(exc), retryable=True, user_message="Publishing failed") from exc


def process_publish_job(publish_job_id: str) -> None:
    """Run one claimed publish job to a terminal state or a scheduled retry."""
    with SessionLocal() as db:
        job = db.get(PublishJob, publish_job_id)
        if job is None:
            logger.warning("Publish job %s not found, skipping", publish_job_id)
            return
        clip = db.get(ClipJob, job.clip_id)
        clip_path = storage.path_for(clip.media_key) if clip and clip.media_key else None
        if clip_path is None or not clip_path.is_file():
            _finish_attempt(PublishJob, publish_job_id, retryable=False, error="Clip is unavailable")
            return
        target = job.target
        attempt = job.attempts
        title = job.title or (clip.video.title or "VidClipper clip")
        caption = job.caption or ""
        privacy = job.privacy or "private"
        public_url = storage.public_media_url(clip.media_key)
        try:
            access_token, account_id = _resolve_publish_token(job, db)
        except PublishError as exc:
            _finish_attempt(
                PublishJob, publish_job_id, retryable=exc.retryable, error=exc.user_message
            )
            return

    summary = {
        "publish_job_id": publish_job_id,
        "target": target.value,
        "attempt": attempt,
        "outcome": None,
        "error_class": None,
    }
    try:
        req = PublishRequest(
            # Instagram pulls the video from the public URL instead.
            clip_local_path=None if target == PublishTarget.instagram else clip_path,
            clip_public_url=public_url,
            title=title,
            caption=caption,
            privacy=privacy,
            access_token=access_token,
            account_id=account_id,
        )
        try:
            result = PUBLISHERS[target](req)
        except PublishError as exc:
            logger.error(
                "Publish job %s failed (retryable=%s, attempt %d/%d): %s",
                publish_job_id,
                exc.retryable,
                attempt,
                MAX_ATTEMPTS,
                exc,
            )
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = _finish_attempt(
                PublishJob, publish_job_id, retryable=exc.retryable, error=exc.user_message
            )
            return
        except Exception as exc:
            logger.exception("Publish job %s crashed", publish_job_id)
            summary["error_class"] = type(exc).__name__
            summary["outcome"] = _finish_attempt(
                PublishJob, publish_job_id, retryable=True, error="Publishing failed"
            )
            return

        with SessionLocal() as db:
            job = db.get(PublishJob, publish_job_id)
            if job is not None:
                job.status = ClipStatus.completed
                job.error = None
                job.external_url = result.external_url
                job.external_id = result.external_id
                job.completed_at = _now()
                db.commit()
        summary["outcome"] = "completed"
        logger.info("Publish job %s completed -> %s", publish_job_id, result.external_url)
    finally:
        logger.info("%s%s", "PUBLISH_SUMMARY ", json.dumps(summary))


# ---- Sweeps ----


def run_sweep() -> None:
    """Recover jobs whose worker died mid-run, and apply clip retention."""
    now = _now()
    stale_before = now - timedelta(seconds=STALE_PROCESSING_SECONDS)
    for model in (ClipJob, PublishJob):
        with SessionLocal() as db:
            stale_ids = db.scalars(
                select(model.id).where(
                    model.status == ClipStatus.processing, model.updated_at < stale_before
                )
            ).all()
        for job_id in stale_ids:
            outcome = _finish_attempt(
                model, job_id, retryable=True, error="Processing was interrupted"
            )
            logger.warning("Sweep: stale processing job %s -> %s", job_id, outcome)

    retention_days = get_settings().clip_retention_days
    if retention_days > 0:
        cutoff = now - timedelta(days=retention_days)
        with SessionLocal() as db:
            expired = db.scalars(
                select(ClipJob).where(
                    ClipJob.status == ClipStatus.completed,
                    ClipJob.completed_at < cutoff,
                    ClipJob.media_key.is_not(None),
                )
            ).all()
            for clip in expired:
                storage.delete(clip.media_key)
                storage.delete(clip.thumb_key)
                clip.media_key = None
                clip.thumb_key = None
                logger.info("Sweep: deleted files of expired clip %s", clip.id)
            db.commit()


def warn_if_ass_filter_missing() -> None:
    """Startup probe: captioned vertical renders burn subtitles through
    ffmpeg's `ass` filter (libass). A build without it fails every captioned
    job at render time — warn loudly at startup instead. Never crashes."""
    try:
        returncode, stdout, _ = clipper._run_process(
            ["ffmpeg", "-hide_banner", "-filters"], timeout=30
        )
    except Exception:
        logger.warning("Could not probe ffmpeg filters for libass support", exc_info=True)
        return
    # Filter listing lines look like " T.. ass   V->V   Render ASS subtitles".
    if returncode != 0 or not re.search(r"^\s*\S+\s+ass\s+", stdout, re.MULTILINE):
        logger.warning(
            "ffmpeg is missing the 'ass' filter (libass): caption burn-in "
            "will fail for every captioned render"
        )


# ---- Loop ----


def run_once() -> tuple[str, str] | None:
    """Claim and run one job; returns what ran, or None if the queue is empty."""
    claimed = claim_next_job()
    if claimed is None:
        return None
    kind, job_id = claimed
    model, handler = (ClipJob, process_job) if kind == "clip" else (PublishJob, process_publish_job)
    with Heartbeat(model, job_id):
        handler(job_id)
    return claimed


def run_forever() -> None:
    warn_if_ass_filter_missing()
    logger.info("Worker started, polling the job queue")
    last_sweep = 0.0
    backoff = ERROR_BACKOFF_INITIAL_SECONDS
    while True:
        try:
            if time.monotonic() - last_sweep >= SWEEP_INTERVAL_SECONDS:
                run_sweep()
                last_sweep = time.monotonic()
            ran = run_once()
            backoff = ERROR_BACKOFF_INITIAL_SECONDS
        except Exception:
            # Database unreachable or similar: back off, never crash-loop.
            logger.exception("Worker loop error; retrying in %.0fs", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, ERROR_BACKOFF_MAX_SECONDS)
            continue
        if ran is None:
            time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    run_forever()
