#!/bin/bash
# Runs inside LocalStack once it is ready: create the local S3 bucket and SQS queues.
set -euo pipefail

awslocal s3 mb s3://vidclipper-clips || true
awslocal sqs create-queue --queue-name vidclipper-jobs-dlq
DLQ_ARN=$(awslocal sqs get-queue-attributes \
  --queue-url http://localhost:4566/000000000000/vidclipper-jobs-dlq \
  --attribute-names QueueArn --query 'Attributes.QueueArn' --output text)
awslocal sqs create-queue --queue-name vidclipper-jobs \
  --attributes "{\"VisibilityTimeout\":\"900\",\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"${DLQ_ARN}\\\",\\\"maxReceiveCount\\\":\\\"3\\\"}\"}"
echo "LocalStack resources ready"
