# VidClipper Architecture

## Frontend

Next.js
App Router
TypeScript
Tailwind
shadcn/ui

Responsibilities:

- URL input
- video metadata
- player
- timeline
- timestamp selection
- job creation
- job status
- share pages
- responsive UI

## Backend

FastAPI
SQLAlchemy
PostgreSQL
Better Auth (self-hosted in the Next.js app)
SQS

Responsibilities:

- authentication
- authorization
- source resolution
- clip CRUD
- job creation
- job state
- API contracts

## Worker

Python
yt-dlp
FFmpeg
SQS

Responsibilities:

- consume jobs
- resolve source
- retrieve required media segments
- process media
- validate output
- upload to S3
- update job state

## Infrastructure

AWS:

- VPC
- ECS Fargate
- ALB
- RDS PostgreSQL
- SQS
- SQS DLQ
- S3
- CloudFront
- ECR
- GitHub OIDC

## Critical properties

Jobs must be idempotent.

Workers must tolerate SQS redelivery.

URLs are untrusted input.

FFmpeg must never receive unsanitized shell commands.

Temporary media must be cleaned.

S3 objects should remain private.

Signed URLs should be used where appropriate.

API and workers must scale independently.