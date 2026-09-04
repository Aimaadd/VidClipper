"""CI-only worker-loop integration test (P2-11 tier 2).

Drives ONE real worker receive -> process -> delete iteration against actual
(LocalStack) SQS and S3 plus a real Postgres — the seams the unit suite fakes
out. The clip job runs with FAKE_MEDIA=1, so extraction renders a local
ffmpeg testsrc clip deterministically instead of touching the network.

Guarded by CI_INTEGRATION=1 (set only in the backend-integration CI job) so
the normal unit suite collects and skips this file. Expected environment,
wired up in .github/workflows/ci.yml:

    DATABASE_URL   -> the job's postgres:16 service container
    AWS_ENDPOINT_URL / SQS_QUEUE_URL / S3_BUCKET -> localstack/localstack:4
                      (queue + bucket pre-created by the workflow)
    FAKE_MEDIA=1   -> deterministic local extraction (no network)
"""

import json
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("CI_INTEGRATION") != "1",
    reason="integration-only: needs Postgres + LocalStack (set CI_INTEGRATION=1)",
)


@pytest.fixture()
def integration_settings():
    """Sanity-check the environment before touching anything real."""
    from app.config import get_settings

    settings = get_settings()
    assert settings.aws_endpoint_url, (
        "AWS_ENDPOINT_URL must point at LocalStack — refusing to run against real AWS"
    )
    assert settings.fake_media, "FAKE_MEDIA=1 required (extraction must not hit the network)"
    assert "sqlite" not in settings.database_url, "integration test needs a real Postgres"
    return settings


def _receive_clip_message(sqs, queue_url: str, clip_job_id: str) -> dict:
    """Receive until our job's message shows up (tolerates unrelated leftovers)."""
    for _ in range(5):
        resp = sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=10,
            AttributeNames=["ApproximateReceiveCount"],
        )
        for message in resp.get("Messages", []):
            if json.loads(message["Body"]).get("clip_job_id") == clip_job_id:
                return message
    pytest.fail("enqueued clip-job message never arrived from SQS")


def test_worker_loop_completes_fake_clip_job(integration_settings):
    from app.aws import enqueue_clip_job, s3_client, sqs_client
    from app.db import SessionLocal
    from app.models import ClipJob, ClipStatus, Platform, Video
    from worker.main import MessageOutcome, process_job

    settings = integration_settings

    # Arrange: a resolved video + queued clip job, exactly as the API creates
    # them (unique source_id so reruns don't trip the dedup constraint).
    with SessionLocal() as db:
        video = Video(
            platform=Platform.youtube,
            source_url="https://www.youtube.com/watch?v=ci-integration",
            source_id=f"ci-{uuid.uuid4().hex[:12]}",
            title="CI integration source",
            duration_seconds=60.0,
        )
        db.add(video)
        db.flush()
        clip = ClipJob(video_id=video.id, start_seconds=1.0, end_seconds=4.0)
        db.add(clip)
        db.commit()
        clip_job_id = clip.id

    # Act: enqueue through the app helper, then run one worker-loop iteration
    # by hand — real ReceiveMessage, the real process_job (fake extraction +
    # real S3 upload + real DB transitions), real DeleteMessage.
    enqueue_clip_job(clip_job_id)

    sqs = sqs_client()
    message = _receive_clip_message(sqs, settings.sqs_queue_url, clip_job_id)
    receive_count = int(message.get("Attributes", {}).get("ApproximateReceiveCount", "1"))

    outcome = process_job(clip_job_id, receive_count)
    assert outcome is MessageOutcome.DELETE

    sqs.delete_message(
        QueueUrl=settings.sqs_queue_url, ReceiptHandle=message["ReceiptHandle"]
    )

    # Assert: the clip object landed in (LocalStack) S3 ...
    s3_key = f"clips/{clip_job_id}.mp4"
    head = s3_client().head_object(Bucket=settings.s3_bucket, Key=s3_key)
    assert head["ContentLength"] > 0

    # ... and the row reached its terminal state.
    with SessionLocal() as db:
        row = db.get(ClipJob, clip_job_id)
        assert row is not None
        assert row.status == ClipStatus.completed
        assert row.s3_key == s3_key
        assert row.completed_at is not None
        assert row.error is None
