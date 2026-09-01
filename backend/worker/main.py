"""SQS consumer: pulls clip jobs, extracts sections, uploads results to S3."""

import json
import logging
import tempfile
from pathlib import Path

from app.aws import s3_client, sqs_client
from app.config import get_settings
from app.db import SessionLocal
from app.models import ClipJob, ClipStatus
from worker.clipper import ClipExtractionError, extract_clip

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("worker")

# SQS visibility timeout should exceed the longest job; jobs are retried
# (up to the queue's maxReceiveCount) and then land in the DLQ.
WAIT_TIME_SECONDS = 20


def process_job(clip_job_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is None:
            logger.warning("Clip job %s not found, skipping", clip_job_id)
            return
        if clip.status == ClipStatus.completed:
            logger.info("Clip job %s already completed, skipping", clip_job_id)
            return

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
        logger.error("Clip job %s failed: %s", clip_job_id, exc)
        with SessionLocal() as db:
            clip = db.get(ClipJob, clip_job_id)
            if clip is not None:
                clip.status = ClipStatus.failed
                clip.error = str(exc)
                db.commit()
        return

    with SessionLocal() as db:
        clip = db.get(ClipJob, clip_job_id)
        if clip is not None:
            clip.status = ClipStatus.completed
            clip.s3_key = s3_key
            db.commit()
    logger.info("Clip job %s completed -> s3://%s/%s", clip_job_id, settings.s3_bucket, s3_key)


def run_forever() -> None:
    settings = get_settings()
    sqs = sqs_client()
    logger.info("Worker started, polling %s", settings.sqs_queue_url)
    while True:
        resp = sqs.receive_message(
            QueueUrl=settings.sqs_queue_url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=WAIT_TIME_SECONDS,
        )
        for message in resp.get("Messages", []):
            try:
                body = json.loads(message["Body"])
                process_job(body["clip_job_id"])
            except Exception:
                logger.exception("Unexpected error processing message; leaving for retry/DLQ")
                continue
            sqs.delete_message(
                QueueUrl=settings.sqs_queue_url,
                ReceiptHandle=message["ReceiptHandle"],
            )


if __name__ == "__main__":
    run_forever()
