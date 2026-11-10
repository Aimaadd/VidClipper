# VidClipper Backlog

VidClipper is a local, single-user app. The earlier SaaS production audit
(AWS hosting, accounts, multi-user abuse controls) no longer applies and was
retired when the project went local; it is in git history before the
"local app" cleanup if ever needed.

## Open

- **No delete in the UI.** Clips accumulate in the media volume unless
  `CLIP_RETENTION_DAYS` is set. Add a delete action to My Clips and the
  clip page (row + files).
- **Instagram token renewal.** Instagram's long-lived token lasts about 60
  days and is not refreshed automatically (`GET
  graph.instagram.com/refresh_access_token`); today you reconnect on the
  Accounts page.
- **YouTube extraction is not exercised in CI.** GitHub's runners are
  bot-checked by YouTube, so the canary only warns there. Watch local
  clips after bumping yt-dlp.
- **Kick canary is non-blocking.** Promote it to required after a green
  streak.
- **Copy-path end trim on real YouTube.** The `-copyts` trim is only
  verified with fakes; add a canary assertion on delivered duration.
- **Old dev databases.** Migration 0008's unique (platform, source_id)
  constraint assumes no duplicate video rows; a long-lived dev database
  from before it may need duplicates removed first.

## Done (local app cleanup)

- Removed accounts, hosting (Terraform/ECS/deploy workflow, production
  canary), LocalStack, and multi-user rate limits / job caps.
- Job queue moved into PostgreSQL (`FOR UPDATE SKIP LOCKED` claiming,
  retry backoff, heartbeat + stale-job sweep); clips stored in a local
  media folder and served by the API with range support.
- Publishing kept, with backend OAuth connect flows and an Accounts page
  that walks through each platform's setup.
