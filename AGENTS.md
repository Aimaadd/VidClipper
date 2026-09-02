# VidClipper Agent Instructions

You are working on VidClipper.

Before changing code:

1. Read PRODUCT.md.
2. Read ARCHITECTURE.md.
3. Read ROADMAP.md if present.
4. Inspect the existing implementation.
5. Do not rewrite working architecture without justification.

## Architecture rules

Do not replace:

- AWS
- ECS
- SQS
- S3
- CloudFront
- PostgreSQL
- FastAPI
- Next.js

Do not introduce:

- Kubernetes
- Kafka
- unnecessary microservices
- GPU infrastructure
- unnecessary Redis infrastructure

## Engineering principles

Prefer:

- simple systems
- explicit state machines
- idempotent jobs
- typed interfaces
- testable code
- observability
- small modules

Avoid:

- speculative abstractions
- duplicated logic
- magic constants
- giant files
- hidden side effects

## Video processing

Optimize for:

1. network bandwidth
2. latency
3. CPU
4. disk
5. reliability

Never download an entire multi-hour source video if the requested clip can be retrieved partially.

Use stream copy when technically safe.

Transcode only when necessary.

## Security

Treat every user URL as hostile.

Protect against:

- SSRF
- command injection
- path traversal
- DNS rebinding
- malicious media
- resource exhaustion
- oversized downloads
- arbitrary FFmpeg arguments
- unauthorized clip access

Never use shell=True.

## Frontend

The frontend must feel like a deliberately designed product.

Avoid generic AI-generated UI patterns.

Do not blindly add:

- gradients
- glassmorphism
- excessive rounded cards
- excessive shadows
- meaningless icons
- decorative blobs
- giant headings
- arbitrary badges
- excessive whitespace
- excessive animations

Prioritize:

- visual hierarchy
- typography
- spacing
- alignment
- intentional composition
- responsive behavior
- accessibility
- clear interaction states
- product-specific visual identity

Every visual decision should have a reason.