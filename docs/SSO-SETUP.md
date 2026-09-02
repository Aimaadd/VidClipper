# Auth & publishing setup (Better Auth)

VidClipper uses [Better Auth](https://better-auth.com) for authentication. It
runs inside the Next.js frontend (route handlers at `/api/auth/*`) and stores
its tables in the same Postgres the backend uses. There is **no third-party
auth vendor** and no per-MAU cost.

- **Login**: email + password, or "Continue with Google".
- **Linking**: signed-in users link Twitch, TikTok, X, and Kick (and Google)
  from Connected Accounts. Linked Google/TikTok/X tokens are what let the
  worker publish clips; Twitch/Kick are identity links only (no upload API).
- **Instagram** is not a Better Auth provider — it keeps its own first-party
  Business Login connect flow (`/api/connect/instagram`).

The FastAPI backend verifies Better Auth session JWTs (RS256) against the JWKS
Better Auth publishes at `${BETTER_AUTH_URL}/api/auth/jwks`. The worker reads
linked-provider tokens directly from Better Auth's `account` table and
refreshes them via each provider's token endpoint.

## Environment variables

Frontend (Next.js app — Better Auth lives here):

| Var | Purpose |
| --- | --- |
| `BETTER_AUTH_SECRET` | Better Auth signing secret (generate a random 32+ char string) |
| `BETTER_AUTH_URL` | Public origin of the app, e.g. `https://app.vidclipper.com` (dev: `http://localhost:3000`) |
| `DATABASE_URL` | Postgres URL in `postgres://` form (node-postgres) |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Google OAuth (login + YouTube upload) |
| `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` | TikTok OAuth |
| `X_CLIENT_ID` / `X_CLIENT_SECRET` | X (Twitter v2) OAuth |
| `TWITCH_CLIENT_ID` / `TWITCH_CLIENT_SECRET` | Twitch OAuth (linking only) |
| `KICK_CLIENT_ID` / `KICK_CLIENT_SECRET` | Kick OAuth (linking only) |

Backend (API + worker):

| Var | Purpose |
| --- | --- |
| `BETTER_AUTH_URL` | Same origin; used to locate the JWKS for JWT verification |
| `DATABASE_URL` | Postgres URL in `postgresql+psycopg://` form (SQLAlchemy) |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Worker refreshes YouTube (Google) tokens |
| `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` | Worker refreshes TikTok tokens |
| `X_CLIENT_ID` / `X_CLIENT_SECRET` | Worker refreshes X tokens |
| `INSTAGRAM_APP_ID` / `INSTAGRAM_APP_SECRET` / `INSTAGRAM_REDIRECT_URI` | Instagram connect flow (API only) |
| `FRONTEND_BASE_URL` | Where the API redirects the browser after Instagram connect |

In AWS these are wired in `infra/terraform` — secrets in Secrets Manager
(`better-auth-secret`, `google-client-secret`, `tiktok-client-secret`,
`x-client-secret`, `twitch-client-secret`, `kick-client-secret`,
`instagram-app-secret`, `database-url-node`), client IDs as plain task env.
Set each secret value out-of-band with `aws secretsmanager put-secret-value`
before deploying; ECS won't start a task whose referenced secret is empty.

## Registering each provider

You register the OAuth apps directly with each platform (no Clerk middleman).
For each, the **redirect/callback URL** is:

```
${BETTER_AUTH_URL}/api/auth/callback/<provider>
```

e.g. `https://app.vidclipper.com/api/auth/callback/google` (Instagram is the
exception: `${PUBLIC_URL}/api/connect/instagram/callback`).

### Google (login + YouTube Shorts)
1. Google Cloud console: create a project, enable **YouTube Data API v3**.
2. Configure the OAuth consent screen. The `youtube.upload` scope is
   **sensitive** and requires Google verification before non-test users can
   grant it; until verified, uploads are forced private and only test users
   work.
3. Create an OAuth client (Web). Add the Google callback URL. Copy the client
   ID/secret into `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.
   Scopes Better Auth requests: `openid email profile
   https://www.googleapis.com/auth/youtube.upload`.

### TikTok (publishing)
1. TikTok for Developers: create an app, add the **Content Posting API**
   product and the Login Kit.
2. Scopes: `user.info.basic`, `video.publish`. Public posting requires
   passing TikTok's audit; unaudited apps can only post `SELF_ONLY` and to
   private accounts (5 users/day).
3. Copy the client key/secret into `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`.

### X / Twitter (publishing)
1. X developer portal: create an app with OAuth 2.0 (confidential client).
2. Scopes: `tweet.read tweet.write users.read offline.access media.write`.
   `offline.access` is required so we receive a refresh token.
3. Note posting volume needs a paid API tier (the free tier is very small).
4. Copy the client ID/secret into `X_CLIENT_ID` / `X_CLIENT_SECRET`.

### Twitch, Kick (linking only)
1. Twitch: register an app in the Twitch developer console; scope
   `user:read:email`. Kick: register an OAuth app (OAuth 2.1 + PKCE at
   `id.kick.com`); scope `user:read`.
2. These provide identity links only — VidClipper cannot publish to Twitch or
   Kick (no upload API). Copy the credentials into the `*_CLIENT_ID/SECRET`
   pairs above.

### Instagram Reels (publishing)
1. Meta developer app with **Instagram Business Login**; permissions
   `instagram_business_basic`, `instagram_business_content_publish` (requires
   Meta app review, ~2-4 weeks).
2. Users must have an Instagram **Business or Creator** account linked to a
   Facebook Page. 100 posts / 24h / account.
3. Set `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`, and `INSTAGRAM_REDIRECT_URI`
   = `${PUBLIC_URL}/api/connect/instagram/callback`.

## Dev vs. production

Everything works locally against each platform's sandbox/test tier:
email + Google login work as soon as you set `BETTER_AUTH_SECRET` and the
Google client credentials; TikTok posts privately (unaudited), YouTube uploads
private (unverified), and Instagram works with your own test business account.
Public posting on each platform unlocks as its review/audit completes.

## Local dev quick start

1. Frontend: copy `frontend/.env.local.example` to `.env.local`, set
   `BETTER_AUTH_SECRET` (any random string) and `DATABASE_URL`
   (`postgres://vidclipper:vidclipper@localhost:5432/vidclipper`). Add Google
   credentials to test SSO; the rest are optional until you link them.
2. Backend/worker: `docker compose up` reads the same provider vars from your
   shell environment (all optional/empty by default).
3. Better Auth's tables are created by the schema migration shipped in the
   backend Alembic migrations, so `alembic upgrade head` (run automatically by
   the api container) provisions them alongside the app tables.
