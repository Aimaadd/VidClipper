# VidClipper

## Product

VidClipper allows users to create shareable video clips from
YouTube, Twitch and Kick without downloading the entire source video.

User flow:

1. Paste video URL.
2. Resolve metadata.
3. Preview/scrub the source video when supported.
4. Select start/end timestamps.
5. Create clip.
6. Worker fetches only the required media segments.
7. FFmpeg processes the clip.
8. Clip is uploaded to S3.
9. CloudFront serves the finished MP4.
10. User receives a shareable clip URL.

## Core value proposition

Fast clipping without downloading entire multi-hour videos.

## Vertical clips and captions

Beyond the original 16:9 clip, users can render a vertical 9:16 clip for
TikTok/Reels/Shorts:

- Layout templates: split (facecam over gameplay), picture-in-picture,
  blurred-background fill, and full crop.
- Users position the facecam/gameplay crop regions manually on a preview
  frame of the source (no computer vision needed).
- Optional burned-in auto-captions, transcribed on-worker with
  faster-whisper (CPU, no GPU), styled via presets.

Vertical/caption clips are always a re-encode (they cannot stream-copy), so
they are heavier and are the natural paid-tier feature.

## Constraints

- Maximum clip duration: 5 minutes.
- YouTube, Twitch and Kick.
- Kick does not have an embeddable player.
- API must remain stateless.
- Workers must be independently scalable.
- SQS is the job queue.
- S3 stores finished clips.
- CloudFront serves clips.
- PostgreSQL stores application state.
- ECS Fargate runs API, worker and frontend.

## Product priorities

1. Reliability
2. Clip generation speed
3. Low bandwidth consumption
4. Excellent UX
5. Security
6. Low infrastructure cost
7. Scalability

## Non-goals

Do not introduce Kubernetes.
Do not replace SQS with Kafka.
Do not replace AWS with another cloud.
Do not introduce unnecessary microservices.
Do not download entire source videos.