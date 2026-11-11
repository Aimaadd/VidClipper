# VidClipper Architecture

A local, single-user app. Everything runs on your machine: the backend in
Docker Compose, the frontend with `npm run dev`.

```text
Browser ── Next.js (localhost:3000)
   │
   └──── FastAPI (localhost:8000) ── PostgreSQL ── Worker ── yt-dlp / FFmpeg
              │                         ▲            │
              └── /media ── media folder ┴────────────┘
```

## Frontend (`frontend/`)

Next.js (App Router), TypeScript, Tailwind, shadcn/ui.

- URL input, embedded player, timeline and timestamp selection
- vertical layout, caption and title options, with live previews
- clip status polling, player and download
- clip pages (`/c/{slug}`), My Clips (ids kept in localStorage)
- publish dialog (now or scheduled), Scheduled page
- Accounts page for connecting publishing platforms

## Backend (`backend/app`)

FastAPI, SQLAlchemy, Alembic, PostgreSQL.

- source resolution (yt-dlp metadata, cached in `videos`)
- clip and publish job creation: inserting a `queued` row is the enqueue;
  a scheduled post is a publish job whose `available_at` is the requested time
- scheduled post list and cancel
- clip reads, including a batch read for My Clips
- clip files from the media folder at `/media/clips/{id}.mp4|jpg`
  (range requests, download disposition)
- OAuth connect flows for publishing (`app/oauth.py`); tokens in
  `platform_connections`, one row per platform

## Worker (`backend/worker`)

Python, yt-dlp, FFmpeg, faster-whisper.

- claims the oldest runnable `queued` job with
  `SELECT ... FOR UPDATE SKIP LOCKED`
- retrieves only the needed media segments, processes, validates
- renders vertical layouts, captions (faster-whisper) and titles as one
  ffmpeg encode; titles and captions are `.ass` subtitles burned in by libass
- saves the clip and thumbnail atomically into the media folder
- publishes clips to connected platforms
- retries transient failures with backoff (3 attempts); a heartbeat keeps
  running jobs fresh, and a sweep requeues jobs whose worker died
- optional retention sweep deletes clip files after N days

## Runtime (`docker-compose.yml`)

- `postgres`: application state and the job queue
- `pot-provider`: YouTube proof-of-origin token server for yt-dlp
- `api` and `worker`: one image, sharing the `media` volume

On a VPS, `docker-compose.prod.yml` is layered on top (docs/VPS-SETUP.md):
no published ports except Caddy on 127.0.0.1, a production frontend
container on the same origin as the API, and Tailscale publishing the app
privately. Caddy's second entrance (127.0.0.1:8081) serves only
`/media/clips/{id}.mp4`, for Instagram, which downloads clips itself.

## Critical properties

Jobs must be idempotent and safe to run again after a crash.

URLs are untrusted input.

FFmpeg and yt-dlp receive argv lists, never shell strings.

Temporary media must be cleaned.

Media keys resolve only inside the media folder.
