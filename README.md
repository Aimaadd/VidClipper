# VidClipper

> [!WARNING]
> **No longer maintained.** This repository is shared for reference only and is no longer actively maintained.

Clip any moment from YouTube, Twitch or Kick on your own machine: paste a
link, pick your in/out points, get an MP4 in seconds. The whole video is
never downloaded: the worker fetches only the HLS/DASH segments covering
the requested range (`yt-dlp --download-sections` + `ffmpeg`).

Also included: vertical 9:16 layouts with burned-in auto-captions, title
text over the video, and publishing (now or scheduled) to YouTube Shorts,
TikTok, X and Instagram Reels.

VidClipper is a local, single-user app: no accounts, no hosting.

## Run it

Requirements: Docker, Node 20+.

```bash
# Backend: API (localhost:8000), worker, Postgres, YouTube token helper
docker compose up -d --build

# Frontend (localhost:3000)
cd frontend
cp .env.local.example .env.local
npm install
npm run dev
```

Open http://localhost:3000, paste a video link and create a clip. Clips are
stored in the `media` Docker volume and listed under My Clips.

Settings go in `.env` at the project root (read by docker compose):

| Variable | Default | Purpose |
| --- | --- | --- |
| `CLIP_RETENTION_DAYS` | `0` | Delete clip files after N days; `0` keeps them forever |
| `API_PUBLIC_URL` | `http://localhost:8000` | Where the API is reachable; set to an HTTPS tunnel for Instagram/TikTok |
| `GOOGLE_CLIENT_ID` / `_SECRET`, `TIKTOK_CLIENT_KEY` / `_SECRET`, `X_CLIENT_ID` / `_SECRET`, `INSTAGRAM_APP_ID` / `_SECRET` | empty | OAuth apps for publishing |

To publish, open **Accounts** and click **Connect**; the page walks you
through creating each platform's OAuth app. Details:
[docs/PUBLISHING-SETUP.md](docs/PUBLISHING-SETUP.md).

## Run it on a private VPS

To keep VidClipper running all the time (scheduled posts go out even when
your computer is off) while staying reachable only from your own devices,
follow [docs/VPS-SETUP.md](docs/VPS-SETUP.md). It uses Tailscale, so the
server has no open ports on the internet.

## Layout

- `frontend/`: Next.js (App Router, Tailwind, shadcn/ui). Embedded player,
  timeline, vertical layout editor, clip pages, My Clips, Accounts.
- `backend/`: one Python package and Docker image for both processes.
  - `app/`: FastAPI. Video resolve, clip and publish jobs, clip files at
    `/media`, OAuth connect flows. SQLAlchemy models + Alembic migrations.
  - `worker/`: polls the job tables, runs yt-dlp + ffmpeg, saves clips to
    the media folder, publishes to platforms.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the pieces fit together.

## Development

```bash
# Backend tests (in-memory SQLite)
cd backend
uv venv --python 3.12 .venv && uv pip install -r requirements-dev.txt
.venv/bin/pytest -q

# Postgres integration tests (queue locking, a full worker pass); needs the
# compose Postgres and ffmpeg on PATH
DATABASE_URL=postgresql+psycopg://vidclipper:vidclipper@localhost:5432/vidclipper \
  .venv/bin/alembic upgrade head
CI_INTEGRATION=1 FAKE_MEDIA=1 \
  DATABASE_URL=postgresql+psycopg://vidclipper:vidclipper@localhost:5432/vidclipper \
  .venv/bin/pytest tests/test_ci_integration.py -q

# Frontend
cd frontend
npm run lint && npm test && npm run build

# End-to-end (needs the stack running with FAKE_MEDIA=1, which swaps real
# downloads for a generated test clip)
FAKE_MEDIA=1 docker compose up -d --build
npm run e2e
```

The nightly **Extractor Canary** GitHub workflow checks that the pinned
yt-dlp still works against real YouTube, Twitch and Kick videos.

## Notes

- Clips are limited to 5 minutes, and sources to 6 hours.
- To run the backend without Docker, set `MEDIA_DIR` (defaults to
  `backend/data/media`) and run `uvicorn app.main:app` and
  `python -m worker.main` from `backend/`.
