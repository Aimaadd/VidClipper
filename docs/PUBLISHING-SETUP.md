# Publishing setup

Connect your YouTube, TikTok, X and Instagram accounts once on the
**Accounts** page (`/accounts`), and every clip can then be published to
them. Click **Connect** on a platform that isn't set up yet and the page
shows its setup steps, the callback URL to register and the `.env` lines.

How it works:

- The connect flows run in the FastAPI backend (`/api/connect/{target}`). The
  backend redirects to the platform's consent screen, and the platform
  redirects back to `/api/connect/{target}/callback`.
- Tokens are stored in the `platform_connections` table, one row per
  platform. The worker refreshes expired tokens with the same OAuth app
  credentials.
- The OAuth `state` is HMAC-signed (no server session), and X's PKCE
  verifier is derived server-side, so it never travels through the browser.

## Settings (`.env` at the project root)

| Var | Purpose |
| --- | --- |
| `API_PUBLIC_URL` | Where the API is reachable (default `http://localhost:8000`). OAuth callbacks and clip URLs are built from it. |
| `FRONTEND_BASE_URL` | Where the API sends the browser after a connect flow (`/accounts`). |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | YouTube Shorts |
| `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` | TikTok |
| `X_CLIENT_ID` / `X_CLIENT_SECRET` | X |
| `INSTAGRAM_APP_ID` / `INSTAGRAM_APP_SECRET` | Instagram Reels |
| `STATE_SIGNING_SECRET` | Optional HMAC key for OAuth state. Defaults to the platform's client secret. |

A platform can connect once both of its credentials are set. Restart the
backend after editing `.env`: `docker compose up -d api worker`.

On a VPS set up with [VPS-SETUP.md](VPS-SETUP.md), the private Tailscale
address is already HTTPS, so no tunnel is needed (Instagram still needs the
public clip entrance from that guide's step 14).

**Instagram and TikTok need HTTPS.** They reject plain-http callback URLs,
localhost included, and Instagram downloads the clip from the API itself. Run
an HTTPS tunnel to the API (for example
`cloudflared tunnel --url http://localhost:8000`), set `API_PUBLIC_URL` to
the tunnel address, and register that callback URL.

## Registering each platform

Register one OAuth app per platform. The **redirect URI** to register is:

```
${API_PUBLIC_URL}/api/connect/<target>/callback
```

where `<target>` is `youtube`, `tiktok`, `x` or `instagram`, for example
`http://localhost:8000/api/connect/youtube/callback` locally.

### YouTube Shorts (Google)
1. Google Cloud console: create a project and enable **YouTube Data API v3**.
2. Configure the OAuth consent screen. The `youtube.upload` scope is
   **sensitive**: until Google verifies the app, only test users you add can
   connect and uploads are forced private. Adding yourself as a test user is
   enough for personal use.
3. Create an OAuth client (Web application) with the redirect URI above, and
   copy the id and secret into `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.
   Requested scope: `https://www.googleapis.com/auth/youtube.upload`.

### TikTok
1. TikTok for Developers: create an app and add **Login Kit** and the
   **Content Posting API**.
2. Scopes: `user.info.basic`, `video.publish`. Until TikTok audits the app,
   posts are `SELF_ONLY` (private).
3. Copy the client key and secret into `TIKTOK_CLIENT_KEY` /
   `TIKTOK_CLIENT_SECRET`.

### X
1. X developer portal: create an app with OAuth 2.0 as a confidential client
   (Web App).
2. Scopes: `tweet.read tweet.write users.read media.write offline.access`.
   `offline.access` is what provides a refresh token.
3. Posting volume needs a paid API tier; the free tier is very small.
4. Copy the client id and secret into `X_CLIENT_ID` / `X_CLIENT_SECRET`.

### Instagram Reels
1. Meta developer app with **Instagram Business Login**; permissions
   `instagram_business_basic` and `instagram_business_content_publish`.
2. The account must be an Instagram **Business or Creator** account. Limit:
   100 posts per 24 hours.
3. Copy the app id and secret into `INSTAGRAM_APP_ID` /
   `INSTAGRAM_APP_SECRET`. Instagram's long-lived token lasts about 60 days;
   reconnect on the Accounts page when it expires.

## Local quick start

1. Add the credentials for the platforms you want to `.env` in the project
   root, then `docker compose up -d api worker`; compose passes them to the
   API and worker.
2. Open `http://localhost:3000/accounts` and click **Connect** for each
   platform.
