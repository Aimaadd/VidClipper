"""S3 and SQS clients (LocalStack-aware via AWS_ENDPOINT_URL)."""

import json
from functools import lru_cache

import boto3

from app.config import get_settings


@lru_cache
def s3_client():
    settings = get_settings()
    return boto3.client(
        "s3", region_name=settings.aws_region, endpoint_url=settings.aws_endpoint_url
    )


@lru_cache
def sqs_client():
    settings = get_settings()
    return boto3.client(
        "sqs", region_name=settings.aws_region, endpoint_url=settings.aws_endpoint_url
    )


def enqueue_clip_job(clip_job_id: str) -> None:
    settings = get_settings()
    # No "kind" key: clip jobs predate the discriminator, and the worker
    # treats a message without one as a clip job for backward compatibility.
    sqs_client().send_message(
        QueueUrl=settings.sqs_queue_url,
        MessageBody=json.dumps({"clip_job_id": clip_job_id}),
    )


def enqueue_publish_job(publish_job_id: str) -> None:
    settings = get_settings()
    sqs_client().send_message(
        QueueUrl=settings.sqs_queue_url,
        MessageBody=json.dumps({"kind": "publish", "publish_job_id": publish_job_id}),
    )


def clip_public_url(s3_key: str | None) -> str | None:
    """CDN URL in prod, presigned S3 URL otherwise."""
    if not s3_key:
        return None
    settings = get_settings()
    if settings.clip_cdn_base_url:
        return f"{settings.clip_cdn_base_url.rstrip('/')}/{s3_key}"
    return s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_bucket, "Key": s3_key},
        ExpiresIn=3600,
    )
