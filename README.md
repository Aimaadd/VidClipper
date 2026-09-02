# VidClipper

Clip any moment from YouTube, Twitch or Kick — paste a link, pick your in/out
points, get a shareable MP4 in seconds. The whole video is never downloaded:
workers fetch only the HLS/DASH segments covering the requested range
(`yt-dlp --download-sections` + `ffmpeg`).

## Architecture

- `frontend/` — Next.js (App Router, Tailwind, shadcn/ui). Embeds the
  platform's own player for scrubbing, dual-thumb timeline slider for
  in/out points, share pages at `/c/{slug}` with OG tags.
- `backend/` — FastAPI API + SQS worker sharing one package and one image.
  - `app/` — resolve endpoint (yt-dlp metadata), clip job CRUD, Better Auth
    session-JWT verification, SQLAlchemy models + Alembic migrations.
  - `worker/` — SQS long-polling consumer running yt-dlp + ffmpeg, uploads
    finished clips to S3.
- `infra/terraform/` — AWS: VPC, ECS Fargate (api / worker / frontend),
  ALB, RDS Postgres (multi-AZ), SQS + DLQ, S3 + CloudFront, worker
  autoscaling on queue depth.
- `.github/workflows/` — CI (lint, build, import checks) and deploy
  (ECR push + ECS rollout via GitHub OIDC).

## Local development

Requirements: Docker, Node 20+, Python 3.12.

```bash
# API (localhost:8000), worker, Postgres and LocalStack (S3 + SQS):
docker compose up --build

# Frontend (localhost:3000):
cd frontend
cp .env.local.example .env.local
npm install
npm run dev
```

Paste a YouTube or Twitch VOD URL on the home page and create a clip.
Clips are served from LocalStack at `http://localhost:4566`.

Auth is optional locally: set the Better Auth keys in `frontend/.env.local` and
`BETTER_AUTH_URL` on the API to enable sign-in and clip history.

### Backend without Docker

```bash
cd backend
uv venv --python 3.12 .venv && uv pip install -r requirements.txt
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload   # API
.venv/bin/python -m worker.main           # worker
```

## Deploying to AWS

1. `cd infra/terraform && terraform init && terraform apply`
2. Create a GitHub OIDC deploy role (ECR push + `ecs:UpdateService`) and set
   the `AWS_DEPLOY_ROLE_ARN` repository variable (plus `NEXT_PUBLIC_API_URL`
   and `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`).
3. Push to `main` — the deploy workflow builds both images and rolls the
   ECS services.

Configuration knobs live in `infra/terraform/variables.tf` (worker fleet
size, clip retention days, DB instance class, provider OAuth credentials, CORS origins).

## Notes

- Clip length is capped at 5 minutes (`MAX_CLIP_SECONDS`); S3 lifecycle
  rules delete clips after 30 days by default.
- Kick VODs work for extraction, but Kick has no embeddable player, so the
  UI falls back to manual timestamp entry.
- Downloading platform content may be restricted by each platform's terms
  of service; review before launching publicly.
