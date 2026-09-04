# VidClipper Production Backlog

Synthesized from six parallel audits (architecture, security, video pipeline, QA,
performance, UI) run on 2026-09-02. Audit only — nothing here is implemented yet.

Priorities: P0 blocks launch. P1 must land before meaningful traffic. P2 soon after.
P3 polish/defense-in-depth. Each task lists the audits that raised it and its
dependencies. Constraint honored throughout: no architecture rewrite — all fixes
stay within Next.js / FastAPI / SQS / S3 / CloudFront / ECS Fargate / Terraform.

## Status — waves 1–2 completed 2026-09-02

DONE: P0-1 (cert-gated HTTPS; HSTS pending), P0-2 (migrations in deploy),
P0-3 (app-level rate limits; WAF backstop pending), P0-4, P0-5, P0-7,
P0-8 (stream-copy default + re-encode fallback), P0-9, P1-2, P1-4, P1-5
(azp/race/startup warning + prod Terraform guard), P1-6, P1-7, P1-9, P1-10,
P1-11 (state-bucket bootstrap pending AWS), P1-12, P1-13, P1-14, P1-15,
P1-16, P2-1.
DONE (wave 3): P0-6 (bgutil PO token plugin + sidecar in compose/ECS).
Post-implementation review fixes (security/perf/UI re-audits, all P1 findings
closed): XFF last-entry + IP validation + limiter eviction, copy-path remux
no longer trims the requested ending (padded window delivered instead),
inf/NaN clip bounds rejected (+422 serialization handler), expiry derived
from completed_at, Kick channel regex hardened, 96-bit share slugs, deploy
jq patches containers by name, `--` separators in worker commands, slider
label stagger on close thumbs, share fetch 5s timeout, branded 404.
Judge round (2026-09-02): first pass NOT READY with 3 P1 blockers (authed
poll token missing, worker SendMessage IAM, canary API drift) — all fixed in
a99c63d; re-verification verdict: PRODUCTION-READY with operational
prerequisites (state-bucket bootstrap, ECR bootstrap image ordering,
domain + ACM cert, Clerk config, OIDC deploy role, alert_email + SNS
confirmation, WAF rate rules, real Twitch/Kick canary URLs).

Residuals reclassified to P2 with reviewer endorsement (perf re-audit and
judge both passed the current state at the P1 bar):
- P2: prod-side canary emitting CloudWatch metrics (needs a deployed
  environment to exist; CI canary + failure-rate alarms cover until then).
- P2: CloudWatch EMF metrics (JOB_SUMMARY JSON logs are already
  Logs-Insights-queryable for the SLO fields).
- P2: queue-age alarm false-positives on retryable-failure retention
  (alarms.tf); codec-gate fallback re-downloads instead of transcoding the
  local section (clipper.py); clip length runs up to ~10s past the request
  on the copy path (caption added; smart-cut is the precise fix).

No P0 or P1 items remain. Test state: 188 backend + 37 frontend in CI,
lint/build/terraform validate green.

## Feature — vertical 9:16 clips + auto-captions (2026-09-02)

Added StreamLadder-style vertical output with burned-in captions. Verified
end-to-end through the live stack: 1080x1920 H.264/AAC clip with blurred-fill
layout and faster-whisper captions rendered from a real YouTube source.

- Shared contract: backend/app/rendering.py (RenderSpec: layout
  split/pip/fill/crop, normalized region rects, caption presets); ClipJob
  gained a render_spec JSON column (migration 0004). Null spec keeps the
  original 16:9 stream-copy path unchanged.
- Worker: backend/worker/render.py (ffmpeg filtergraph per layout) +
  captions.py (faster-whisper transcription + styled .ass burn-in), routed
  from clipper.py; JOB_SUMMARY extended.
- API: create_clip stores/validates render_spec; new rate-limited
  GET /api/videos/{id}/frame preview-frame endpoint for the region editor.
- Frontend: Output section (Original vs Vertical), layout picker, drag/resize
  region editor over the preview frame, captions toggle + presets;
  render-spec geometry in src/lib/render-spec.ts (unit-tested).
- Infra: whisper "small" model baked into the worker image (no runtime
  download), worker bumped to 2 vCPU / 4 GB (Fargate Spot), COSTS.md updated
  (~$235/mo baseline), canary caption-model probe.

Tests: 265 backend + 77 frontend, all green.

## Feature — multi-provider SSO + publish-to-platforms (2026-09-02)

Google/Twitch/TikTok SSO + Kick custom OAuth via Clerk (multi-account linking
through Clerk's connected-accounts UI), and a Share flow that publishes
finished clips to YouTube Shorts, TikTok, X, and Instagram Reels.

- Data: publish_jobs + platform_connections (migration 0005); PublishTarget
  enum; Clerk-provider mapping. Clerk BAPI client (app/clerk_api.py) fetches
  fresh per-provider OAuth tokens.
- API (app/routes/publish.py): GET /api/connections (merged Clerk + IG state
  with per-target can_publish scope check), POST /api/clips/{id}/publish,
  GET /api/clips/{id}/publishes, Instagram Business Login connect/callback/
  disconnect. Rate-limited + concurrency-capped like clip creation.
- Worker: kind-discriminated SQS messages; process_publish_job dispatcher
  reuses retry classification, heartbeat, and the reconciliation sweep (now
  covers publish jobs). worker/publish/ package: youtube (resumable insert),
  x (chunked v2 upload + tweet), tiktok (creator_info gate + FILE_UPLOAD +
  status poll, privacy compliance), instagram (Reels container + publish).
- Frontend: Clerk SSO surfaces automatically; Connected Accounts opens
  Clerk UserProfile; ShareDialog with per-platform connect state, captions,
  TikTok privacy selector, live publish-status polling, and copy-link / X
  web-intent fallbacks.
- Infra: CLERK_SECRET_KEY + INSTAGRAM_APP_SECRET in Secrets Manager (api +
  worker / api), env wiring in ecs.tf and docker-compose; docs/SSO-SETUP.md
  operator runbook (per-provider registration, scopes, review/audit gates).

Tests: 376 backend + 135 frontend, all green; lint/build/terraform/compose
clean. Live-verified: routes registered, /api/connections 401s without auth,
worker boots with the publish dispatcher. Full publish requires Clerk +
platform credentials (dev/sandbox tiers) per docs/SSO-SETUP.md.

Follow-ups (P2/P3): owner publish controls on the public share page need a
backend ownership signal; Instagram top-level-nav connect needs same-site
cookies or a signed-state param on cross-origin deploys; TikTok multi-chunk
upload for very large clips; per-plan gating of publishing ties into
monetization.

## Migration — Clerk -> Better Auth (2026-09-02)

Replaced Clerk with self-hosted Better Auth (1.7.2) in the Next.js app; data
in our existing Postgres, $0. Email + Google login; account linking for
Twitch/TikTok/X/Kick (Twitch/Kick link-only). Provider OAuth tokens stored
plaintext in Better Auth's `account` table (RDS-encrypted at rest) and
refreshed Python-side by the worker so publishing needs no auth-vendor API.

- Backend: auth.py verifies Better Auth RS256 session JWTs via its JWKS
  (sub = auth_user_id); migration 0006 renamed users.clerk_user_id ->
  auth_user_id; clerk_api.py replaced by connections.py (reads the `account`
  table + refreshes Google/TikTok/X tokens); migration 0007 provisions Better
  Auth's tables (user/session/account/verification/jwks) so one Alembic path
  builds the whole schema.
- Frontend: Better Auth server config + client, JWT plugin (RS256), pg Pool,
  gated social providers, account linking (allowDifferentEmails); Clerk
  components replaced by a sign-in dialog + Connected Accounts panel;
  @clerk/nextjs removed.
- Infra: Clerk secret -> better-auth-secret + per-provider OAuth secrets;
  frontend task gets a node-form DATABASE_URL and DB access; docs/SSO-SETUP.md
  rewritten for direct provider registration.

Verified live: email sign-up -> session -> RS256 JWT -> FastAPI verifies via
JWKS -> user provisioned by auth_user_id (200); no-auth 401. Tests: 376
backend + 142 frontend; lint/build (clean with BETTER_AUTH_SECRET set),
terraform validate, compose config all green. Connections endpoint
Postgres-abort bug fixed (db.rollback() on the degrade path).

Follow-ups (P2/P3): enable the full render probe in the canary once deployed;
verify ffmpeg has libass in any future base-image change; consider
subject/face auto-tracking for regions; per-plan gating of vertical/caption
jobs ties into the monetization work.

## Status — P2 stability wave completed 2026-09-02

All remaining P2 items closed; only P3 polish remains.

- P2-2 SG scoping (ALB→task 8000/3000 only), P2-10 backlog-per-task
  target tracking (metric math visible/RunningTaskCount + longer scale-in
  cooldown).
- P2-3 delivery headers (immutable cache + attachment disposition), share
  page revalidate 60 + React cache() dedupe.
- P2-4 poll efficiency: ETag/304 on GET /api/clips/{id}, 2s→5s poll backoff
  after 30s, Content-Type only sent when a body exists (no preflight per
  poll).
- P2-5 video dedup: unique (platform, source_id) + IntegrityError-safe
  upsert in resolve (migration 0008).
- P2-6 frontend contract: strict parseTime, config-driven max clip length
  via GET /api/config, unknown-duration mode (slider hidden, manual times).
- P2-7 thumbnails: worker poster frame → S3, thumb_s3_key, share og:image
  + history thumbnails.
- P2-8 phases: coarse downloading/rendering/uploading phase on clip_jobs,
  surfaced under the progress bar and in history.
- P2-9 muxed-HLS format ordering for Twitch/Kick (no double audio fetch).
- P2-11 CI tiers 2–3: alembic upgrade + drift check against a real Postgres
  service, LocalStack worker-loop integration test (CI_INTEGRATION=1),
  Playwright E2E on the compose stack via the FAKE_MEDIA seam (sign-up →
  create → Ready → share page), all wired in ci.yml.
- P2-12 error/empty design pass: shared Alert, "Open on Kick" fallback
  button, history single-list redesign, branded 404.
- Residual P2s from the judge round: prod-side canary (worker/canary.py +
  Terraform schedule/alarm), EMF metrics from JOB_SUMMARY, retry-resend
  (delete + re-send with attempt count) so queue-age alarms don't
  false-positive, codec-gate now transcodes the local section instead of
  re-downloading, copy-path end trim via -copyts (requested end honored,
  keyframe-padded start only).
- Auth hardening: clip creation now requires a signed-in user (401
  otherwise); UI shows a sign-in dialog in place of Create. Compose wires
  BETTER_AUTH_JWKS_URL through host.docker.internal (host-gateway) so the
  containerized API can verify JWTs minted by the host-run Next dev server —
  same wiring the CI E2E job uses.

Verified: 451 backend + 172 frontend unit tests, LocalStack integration
test, Playwright E2E, lint, build, terraform validate, compose config —
all green.

Judge round (2026-09-02, wave 4): 2 P2 findings, both fixed same day —
(1) retry resends now carry DelaySeconds=min(60*attempt, 900) so transient
provider failures back off instead of burning all attempts back-to-back
(delayed messages stay invisible to the queue-age alarm); (2) clip creation
gained a secondary per-IP window (120/hour default) closing the
account-minting amplification left by dropping the anonymous limiter.
New P3s from the same round: migration 0008 assumes no pre-existing
duplicate (platform, source_id) rows (true in prod, may bite long-lived dev
DBs); the -copyts end-trim engagement on real YouTube merge output deserves
a canary assertion on delivered duration. Suite after fixes: 452 backend +
172 frontend, all green. No P0/P1/P2 remain.

---

## P0 — Blocks production launch

### P0-1 HTTPS end to end
Source: security, architect, performance.
The ALB only listens on port 80 (`infra/terraform/ecs.tf`); Clerk bearer tokens and
all traffic cross the internet in plaintext, and the default `cors_origins`
(`https://vidclipper.example.com`) can never match an `http://` frontend origin.
Do: provision domain + ACM certificate, add 443 listener, convert port 80 to a
redirect, set `NEXT_PUBLIC_API_URL`/`cors_origins` to the HTTPS domain, add HSTS.
Depends on: nothing. Blocks: P0-3 (rate limits keyed on real origins), P1-5.

### P0-2 Run DB migrations in production deploys
Source: architect.
No mechanism ever runs `alembic upgrade head` in AWS — first deploy ships an empty
database. Do: run migrations as a one-off ECS task (same image, command override)
in the deploy workflow before rolling services; fail the deploy if migration fails.
Depends on: nothing. Blocks: every future schema change (P1-8 timestamps, P2-7 thumbnails).

### P0-3 Rate limiting and abuse controls
Source: security, performance.
`POST /api/videos/resolve` (spawns yt-dlp, 30s, ~100–200MB RSS) and `POST /api/clips`
(up to 10 min of worker compute) are anonymous and unlimited. A one-line loop scales
the worker fleet to 20 tasks and burns NAT bandwidth indefinitely (~$0.03–0.05 per
forged request); ~40 concurrent resolves exhaust the API thread pool entirely.
Do: per-IP limits (e.g. slowapi: 5/min resolve, 10/hour anonymous clips), per-user/IP
cap on concurrent queued+processing jobs (indexed count in `create_clip`), consider
WAF rate rules on the ALB as backstop.
Depends on: P1-5 helps (auth identifies users) but don't block on it.

### P0-4 Worker retry semantics (error classification)
Source: video, QA, performance, architect — flagged independently by all four.
`process_job` catches `ClipExtractionError`, marks the job `failed`, returns
normally — so `run_forever` deletes the SQS message (`backend/worker/main.py`).
Every transient failure (segment 403, network blip, timeout) is permanent on first
attempt; the `maxReceiveCount=3` redrive and DLQ never fire for extraction errors.
Do: classify errors — retryable (network/403/429/5xx/timeout) → re-raise so the
message redelivers, mark `failed` only when `ApproximateReceiveCount` hits the
limit; permanent (removed/private/unsupported) → mark failed + delete. Extend the
idempotency guard to skip `processing` jobs with fresh `updated_at`.
Depends on: nothing. Blocks: P0-6 (bot-check errors must be retryable), P1-6.

### P0-5 Job terminal-state guarantee
Source: QA, architect, performance.
Jobs strand forever in two ways: (a) message lands in DLQ (S3/DB outage, poison
message) → row stays `processing`; (b) `enqueue_clip_job` fails after DB commit
(`backend/app/routes/clips.py`) → row stays `queued` with no message. The frontend
polls every 2s indefinitely in both cases.
Do: reconciliation sweep in the worker loop (stale `queued` → re-enqueue; stale
`processing` → fail), and a frontend poll cutoff (~5 min → "taking longer than
expected"). Wire the existing DLQ alarm to an SNS topic with a real subscription.
Depends on: P0-4 (shared error/state logic).

### P0-6 YouTube datacenter access strategy (PO tokens / bot detection)
Source: video (verified against yt-dlp 2026.08.19 source).
YouTube challenges datacenter IPs (ECS via NAT); without PO tokens or a client
workaround, resolve and extraction will fail intermittently-to-constantly in
production for the flagship provider — invisible in local dev.
Do: deploy a PO token provider (bgutil plugin + companion) in the worker image or
pin working `--extractor-args` player clients; keep a `--proxy` fallback lever;
treat bot-check errors as retryable + alertable.
Depends on: P0-4 (retryable classification), P1-1 (pinned yt-dlp to validate against).

### P0-7 Resolve endpoint hardening
Source: performance, video, QA.
Sync handler blocks a thread-pool slot (40/process) up to 30s per call; no cache
(yt-dlp runs even for a URL resolved seconds ago); regexes accept channel/playlist/
search URLs, which `--dump-single-json` then enumerates fully.
Do: serve from the `videos` row when fresh (~15 min TTL); bound yt-dlp concurrency
(semaphore or async subprocess); lower timeout 30s → 10s; tighten regexes to
single-video shapes (`watch?v=`, `youtu.be/`, `/shorts/`, `twitch.tv/videos/<id>`,
`kick.com/<channel>/videos/<id>`); add `--playlist-items 1` belt-and-braces.
Depends on: nothing. Complements P0-3.

### P0-8 Clip latency: stop re-encoding every clip
Source: video (source-verified), performance.
`--force-keyframes-at-cuts` silently drops `-c copy` inside yt-dlp's ffmpeg
downloader — every clip is fully re-encoded with libx264 *medium* defaults, no
faststart. This dominates latency (observed ~1.9× realtime locally, worse on
1 vCPU Fargate) and max-length 300s 1080p60 clips plausibly exceed the 600s timeout.
Do in two steps:
1. Immediate flag-level mitigation: `--downloader-args "ffmpeg_o:-preset veryfast
   -movflags +faststart"` (2–3× faster encode + fixes moov-at-end).
2. Stream-copy default: drop `--force-keyframes-at-cuts`, pad section end by ~10s
   (input `-ss` + copy shifts the window back by up to one GOP — without padding the
   clip loses its ending), codec-compatible format selection
   (`bv*[vcodec^=avc1]+ba[acodec^=mp4a]/...`) so copied output is h264/aac MP4;
   keep re-encode as opt-in "precise cut".
Depends on: P1-2 (output validation must land with or before step 2), P1-3 (tests
guard the refactor). Blocks: P3-4 (worker concurrency experiment).

### P0-9 Fix the broken font variable
Source: ui (verified in compiled CSS).
`frontend/src/app/globals.css` maps `--font-sans: var(--font-sans)` — a
self-referential cycle, so Geist is loaded but never applied; the app renders in
the browser default font. One-line fix: `--font-sans: var(--font-geist-sans)`.
Depends on: nothing.

---

## P1 — Before meaningful traffic

### P1-1 Pin yt-dlp + per-platform canaries
Source: video, QA (both ranked it top-5).
`yt-dlp>=2025.1.1` floats — every image build silently adopts a new version; and
extractor breakage (the #1 operational risk) has zero detection today.
Do: pin exactly (`yt-dlp==2026.8.19`), add `curl_cffi` for Kick/Cloudflare;
scheduled bump PRs gated by a canary matrix (per platform: metadata probe + real
5s `extract_clip` + ffprobe assert); production scheduled canary emitting a
CloudWatch metric per platform, alarmed. Alarm on `failed`-rate per platform as backstop.
Depends on: P0-2 (nothing schema-wise, but prod canary needs deployed infra). Blocks: P0-6 validation.

### P1-2 Output validation and size guardrails
Source: video, security.
Nothing verifies the produced MP4 (a truncated file uploads as `completed`), and
nothing caps output size (high-bitrate 5-min sections can fill Fargate's 20GB disk;
`--max-filesize` is ineffective under the ffmpeg downloader).
Do: post-extraction `ffprobe` gate (video+audio streams present, duration within
tolerance, size > 0 and < ceiling), preflight size estimate from resolve metadata
(`tbr × duration`), disk free-space check before starting a job.
Depends on: nothing. Blocks: P0-8 step 2.

### P1-3 Backend/frontend test suite (tier 1) in CI
Source: QA.
Zero automated tests exist; CI only catches build/import errors. Ship first:
pytest — clip validation boundary table (`routes/clips.py`), worker idempotency
four-pack (`worker/main.py`), `detect_platform` table + mocked `fetch_metadata`
failures, auth paths with a test JWKS; vitest — `formatTime`/`parseTime` tables,
ClipEditor clamp logic, poll-stops-on-terminal with fake timers. Add to CI.
Depends on: nothing. Blocks (as regression guard): P0-4, P0-7, P0-8, P1-6.

### P1-4 Subprocess robustness in the worker
Source: video, QA.
`subprocess.run(timeout=)` kills yt-dlp but orphans the ffmpeg grandchild (CPU/disk
leak, accumulates under repeated timeouts); ffmpeg has no reconnect behavior (one
segment reset kills the job); `run_forever` crashes on any SQS receive error.
Do: `Popen(start_new_session=True)` + process-group kill on timeout; add
`--downloader-args "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"`;
try/except + backoff around the poll loop.
Depends on: nothing. Complements P0-4.

### P1-5 Auth enforced in production
Source: security, QA.
Terraform defaults `clerk_issuer = ""` → prod deploys with auth silently disabled.
Also: `azp` check silently skipped when the claim is absent; user provisioning race
(concurrent first requests) 500s on the unique constraint.
Do: make `clerk_issuer` required (or precondition on `environment == "prod"`), loud
startup warning when auth is off; reject missing `azp` when authorized parties are
configured; upsert (`on_conflict_do_nothing` + re-select) in `_get_or_create_user`.
Depends on: P0-1 (tokens must not transit plaintext).

### P1-6 Sanitize user-facing errors
Source: security, video, QA.
Raw yt-dlp stderr is stored in `clip.error` and served on the unauthenticated share
API; resolve 422s surface stderr lines verbatim.
Do: map failures to a small user-facing enum ("Video unavailable", "Region locked",
"Extraction failed — will retry"); raw stderr to logs only; exclude `error` detail
from the public share response. Handle `live_status == "post_live"` and
`duration = None` at resolve with specific messages.
Depends on: P0-4 (error classification is the same taxonomy).

### P1-7 Containers run as non-root
Source: security.
yt-dlp/ffmpeg — the components most exposed to hostile media — run as root with DB
and AWS credentials in reach. Add `USER` to `backend/Dockerfile` (and use the
existing `node` user in `frontend/Dockerfile`).
Depends on: nothing.

### P1-8 Observability baseline
Source: performance, architect.
No metrics, no phase timings, no alarm actions anywhere; SLOs are unmeasurable.
Do: structured per-job summary log (download/encode/upload durations, bytes, format
ids, retry count) + CloudWatch EMF; add `processing_started_at`/`completed_at` to
`clip_jobs`; ALB 5xx / RDS connections / DLQ alarms wired to SNS; route latency
histograms. Suggested SLOs: resolve p95 ≤300ms (cache hit) / ≤5s (miss); e2e 60s
clip p95 ≤45s; job success ≥99.5%; poll p95 ≤100ms.
Depends on: P0-2 (schema change). Gates verification of: P0-8, P2-10.

### P1-9 SQS visibility heartbeat
Source: QA, performance, video.
Worst-case job time (600s extraction + 300s remux + upload) exceeds the 900s
visibility timeout → concurrent duplicate processing of the same job.
Do: `ChangeMessageVisibility` heartbeat every ~5 min during processing (add the IAM
action), plus the staleness-aware `processing` guard from P0-4.
Depends on: P0-4.

### P1-10 NAT cost and egress
Source: performance.
All yt-dlp downloads, S3 uploads and ECR pulls cross a single NAT gateway at
$0.045/GB — ~$0.01–0.02/clip, plausibly the largest infra line item, and a single
point of failure. Do: S3 gateway VPC endpoint (free, one resource); move worker
tasks to public subnets with public IPs (SGs still block ingress) to eliminate NAT
processing on video downloads.
Depends on: nothing.

### P1-11 Deploy integrity
Source: security, architect.
Deploys push mutable `:latest` + `force-new-deployment`: no audit trail, rollback is
guesswork. Terraform state is local. Do: deploy by `${{ github.sha }}` with new task
definition registration, set ECR repos IMMUTABLE, move TF state to S3 backend,
verify the OIDC role is repo+branch-scoped.
Depends on: nothing.

### P1-12 DB connection pool sizing
Source: performance.
Defaults allow up to ~330 potential connections vs ~170–225 max on t4g.small.
Do: worker `pool_size=1, max_overflow=2`; API explicit sizing; CloudWatch alarm on
`DatabaseConnections`.
Depends on: nothing.

### P1-13 Share page resilience
Source: QA, ui.
(a) S3 lifecycle deletes a clip → page still renders an autoplay player pointing at
a 404 (worst first impression on the growth page). (b) API network error → unhandled
throw → Next 500. (c) Still-processing state is a dead end requiring manual reload.
Do: expiry awareness ("This clip has expired") — mirror lifecycle in a DB column or
existence-check on fetch; try/catch around `fetchClip`; client-side auto-poll of
`getSharedClip` with thumbnail + progress treatment while processing.
Depends on: P0-2 if the expiry column route is chosen.

### P1-14 Visual identity minimum
Source: ui.
No favicon (blank tab icon — including on shared links), untouched create-next-app
SVGs in `public/`, zero-chroma palette (pure grayscale), complete dark theme defined
but unreachable (nothing sets `.dark`).
Do: `app/icon.svg` brand mark (play-triangle-in-brackets motif), delete starter
SVGs, one accent hue on `--primary`/`--ring` in both palettes, dark mode via
`prefers-color-scheme`.
Depends on: P0-9. Blocks: P1-15 (slider uses the accent).

### P1-15 Timeline slider = the product's signature interaction
Source: ui.
4px track, 12px thumbs, no time labels, no value feedback, `step=1` keyboard on
multi-hour VODs; hard to grab on touch.
Do: `h-2` track, `size-4` thumbs with ≥40px hit area, accent-colored range,
`formatTime` labels on thumbs + track ends, `largeStep ≈ duration/100`.
Depends on: P1-14.

### P1-16 State/feedback pass
Source: ui.
Humanize status labels (`queued` → "Queued", `completed` → "Ready"); indeterminate
progress bar while queued/processing; resolve-loading skeleton on the homepage;
history page loading skeletons (currently blank-then-pop); restructure the editor
control row into explicit rows with Create Clip as the terminal full-width action.
Depends on: P1-14 (accent for progress bar). Pairs with P0-5's poll cutoff.

---

## P2 — Soon after launch

### P2-1 Owner-only clip reads
Source: security. `GET /api/clips/{id}` returns any clip to anyone. Keep
`share/{slug}` public (the product); require owner auth for owned clips; reserve
anonymous access for ownerless clips. Depends on: P1-5.

### P2-2 Security-group port scoping
Source: security. ECS task SG allows TCP 0–65535 from the ALB; scope to 8000/3000.

### P2-3 Clip delivery headers
Source: performance. Upload with `CacheControl: public, max-age=31536000, immutable`
and `ContentDisposition: attachment` (the `download` attribute is ignored
cross-origin — "Download MP4" currently opens a tab). Share page fetch: replace
`cache: "no-store"` with `revalidate: 60` + memoized fetch (page currently fetches
twice per view).

### P2-4 Poll efficiency
Source: performance. ETag/304 on clip status; backoff 2s → 5s after ~30s; stop
sending `Content-Type` on GETs (avoids CORS preflight per poll); drop the
`joinedload` on status polls. Depends on: P0-5 (poll cutoff first).

### P2-5 Video dedup constraint
Source: QA. No unique constraint on `(platform, source_id)` — concurrent resolves
create duplicate rows. Add constraint + upsert. Depends on: P0-2.

### P2-6 Frontend contract fixes
Source: QA, ui. `parseTime` accepts `"1:99"`/`"Infinity"`; clamping can produce
negative start on sub-1s ranges; unknown duration invents a 1-hour timeline (hide
slider, inputs only); `MAX_CLIP_SECONDS` duplicated FE/BE — serve the limit from the
API. Depends on: P1-3 (tests pin behavior first).

### P2-7 Clip thumbnails
Source: video, ui. Generate a poster (`ffmpeg -ss 0.5 -frames:v 1`), upload
alongside the clip, add schema field; use as share-page og:image + history rows.
Depends on: P0-2, P1-2.

### P2-8 Granular progress states
Source: video, ui. Split `processing` into fetching/processing/uploading
transitions in `process_job`; render as steps in the UI. Depends on: P0-2 (enum
migration), P1-16.

### P2-9 Format selection refinements
Source: video. For muxed-HLS providers (Twitch/Kick), prefer `b[height<=1080]/...`
ordering to avoid double-fetching audio; verify codec preferences post-P0-8.
Depends on: P0-8.

### P2-10 Autoscaling on backlog-per-task
Source: performance. Target-tracking on raw queue depth converges on "2 visible
messages total" regardless of fleet size; bursts pay full cold-start ramp. Publish
`backlog_per_task` (metric math or scheduled Lambda) and/or step-scale on
`ApproximateAgeOfOldestMessage`. Depends on: P1-8 (measure first).

### P2-11 CI tiers 2–3
Source: QA. Alembic upgrade against a real Postgres service container + drift
check; worker integration tests against LocalStack (redelivery, DLQ, poison
messages); Playwright E2E via a fake-media seam (`VIDCLIPPER_FAKE_MEDIA=1` swapping
extract/resolve for deterministic testsrc output), including one mobile viewport.
Nightly: real-network E2E + resolve load probe. Depends on: P1-3.

### P2-12 Error/empty state design pass
Source: ui. Shared alert treatment for errors (bordered, tinted) instead of bare
red text; Kick fallback gets an "Open on Kick ↗" button; history page becomes a
single `divide-y` list with thumbnails; custom `app/not-found.tsx`; merge progress
card into the editor card; share-page CTA band ("Clip Your Own Moment").

---

## P3 — Polish / defense in depth

### P3-1 Security hardening extras
Source: security. Baseline CSP + `nosniff` via CloudFront response-headers policy
and Next config; `frontend/.dockerignore` exclude `.env*`; add `--` separator
before URLs in yt-dlp invocations; document `verify_aud: False` rationale;
`https:`-scheme check on thumbnail URLs.

### P3-2 Performance micro-items
Source: performance. Composite index `(user_id, created_at DESC)` when clip_jobs
grows; `preconnect` hints for youtube.com/player.twitch.tv on resolve; remove dead
`NEXT_PUBLIC_API_URL` from the ECS task definition (build-time-only variable).

### P3-3 UI micro-polish
Source: ui. Fixed-width copy button (no reflow on "Copied"); header active-nav
state; platform-aware fallback titles ("YouTube video" not "Untitled video"); one
muted capability line under the homepage form ("Works with YouTube, Twitch and
Kick · clips up to 5:00").

### P3-4 Pipeline cleanups
Source: video, performance. Remove redundant `--remux-video mp4`; add
`--no-progress`; log download-vs-encode wall time + bytes (skill §22 fields);
consider pinned static ffmpeg build; experiment with 2 concurrent jobs per worker
after P0-8 (requires per-job disk caps + per-message visibility handling).

### P3-5 CloudFront signed URLs for non-shared clips
Source: security. Capability-URL model is fine for shared clips; signed URLs would
add revocation for private ones. Evaluate after P2-1.

---

## Dependency graph

```mermaid
flowchart TD
    P0_1[P0-1 HTTPS] --> P1_5[P1-5 Auth enforced]
    P0_2[P0-2 Migrations in deploy] --> P1_8[P1-8 Observability]
    P0_2 --> P2_5[P2-5 Dedup constraint]
    P0_2 --> P2_7[P2-7 Thumbnails]
    P0_2 --> P2_8[P2-8 Progress states]
    P0_4[P0-4 Retry semantics] --> P0_5[P0-5 Terminal-state guarantee]
    P0_4 --> P0_6[P0-6 YouTube PO tokens]
    P0_4 --> P1_6[P1-6 Error sanitization]
    P0_4 --> P1_9[P1-9 Visibility heartbeat]
    P1_1[P1-1 yt-dlp pin + canary] --> P0_6
    P1_2[P1-2 Output validation] --> P0_8[P0-8 Stream-copy default]
    P1_3[P1-3 Test suite] --> P0_8
    P1_3 --> P0_4
    P1_3 --> P2_6[P2-6 Frontend contract fixes]
    P1_3 --> P2_11[P2-11 CI tiers 2-3]
    P0_8 --> P2_9[P2-9 Format refinements]
    P0_8 --> P3_4[P3-4 Worker concurrency]
    P1_8 --> P2_10[P2-10 Backlog-per-task scaling]
    P0_9[P0-9 Font fix] --> P1_14[P1-14 Visual identity]
    P1_14 --> P1_15[P1-15 Slider redesign]
    P1_14 --> P1_16[P1-16 State/feedback pass]
    P1_5 --> P2_1[P2-1 Owner-only reads]
    P0_5 --> P2_4[P2-4 Poll efficiency]
```

## Suggested execution order

1. **Quick wins first (hours each):** P0-9 font fix, P1-7 non-root user, P1-12 pool
   sizing, P1-10 S3 endpoint, P0-8 step 1 (preset/faststart flags), P2-2 SG scoping.
2. **Reliability core (the critical path):** P1-3 tests → P0-4 retry semantics →
   P0-5 terminal-state guarantee → P1-9 heartbeat → P1-6 error sanitization.
3. **Launch infrastructure:** P0-1 HTTPS, P0-2 migrations, P1-11 deploy integrity,
   P1-5 auth, P0-3 rate limits.
4. **Provider robustness:** P1-1 pin + canary → P0-6 YouTube strategy → P1-2
   validation → P0-8 step 2 stream copy → P1-4 subprocess robustness.
5. **Product feel:** P1-14 identity → P1-15 slider → P1-16 states → P1-13 share page.
6. **Then P2/P3 in listed order.**
