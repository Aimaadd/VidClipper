# SSO + Publishing Setup (Operator Runbook)

VidClipper signs users in through Clerk social connections (Google, Twitch,
TikTok, X, Kick) and reuses those OAuth tokens to publish clips on the user's
behalf. Instagram is the one exception: Meta's Business Login is not a Clerk
provider, so the API implements a first-party connect flow.

This guide covers what to register with each platform, which credentials go
where, and what works before each platform's app review.

## 1. Clerk dashboard

For each provider below, go to **User & Authentication → Social connections**,
enable the provider, and switch it to **custom credentials** (Clerk's shared
dev credentials cannot request publishing scopes and cannot go to production).
Each provider's settings panel shows the **Clerk redirect URL** (e.g.
`https://<your-clerk-domain>/v1/oauth_callback`) — paste that into the
platform's app config as the OAuth callback, and paste the platform's Client
ID/Secret back into the same Clerk panel.

Publishing requires extra scopes beyond sign-in. In each provider's Clerk
panel, add these to the requested scopes:

| Provider | Extra scopes for publishing |
| --- | --- |
| Google | `https://www.googleapis.com/auth/youtube.upload` |
| TikTok | `user.info.basic,video.publish` |
| X / Twitter v2 | `tweet.read tweet.write users.read media.write offline.access` |

### Kick (custom OAuth provider)

Kick is not a built-in Clerk provider. Add it under **Social connections →
Add custom provider** with:

- Authorization URL: `https://id.kick.com/oauth/authorize`
- Token URL: `https://id.kick.com/oauth/token`
- PKCE: **S256** (required by Kick)
- Scopes: `user:read`

Register the app at Kick's developer settings (account settings → Developer)
with the Clerk redirect URL, and paste the Client ID/Secret into the custom
provider form. **Kick is sign-in/account-linking only** — Kick has no video
upload API, so no publish target exists for it.

### Clerk secret key

The **Backend API secret key** (`sk_live_...` / `sk_test_...`, under **API
keys**) is what the backend uses to read users' connected accounts and fetch
fresh per-provider OAuth tokens for publishing. Both the API and the worker
need it — see [env vars](#5-environment-variables--secrets).

## 2. Platform apps

### Google Cloud (YouTube)

1. Create a project, configure the **OAuth consent screen** (external), and
   create an **OAuth client ID** (web application) with the Clerk redirect URL.
2. Enable the **YouTube Data API v3** for the project.
3. `youtube.upload` is a **sensitive scope**: Google requires app
   verification (privacy policy, scope justification, possibly a demo video).
   **Until verified, videos uploaded through the API are locked private** and
   unverified-app warnings appear at consent. Test users you add on the
   consent screen can sign in and upload (private) during development.

### TikTok

1. Create an app on the [TikTok developer portal](https://developers.tiktok.com/),
   add **Login Kit** (for sign-in) and the **Content Posting API** product,
   and enable **Direct Post**.
2. Redirect URL: the Clerk redirect URL. Scopes: `user.info.basic`,
   `video.publish`.
3. Public posting requires passing TikTok's **audit** of the app. Unaudited
   apps can post only as **`SELF_ONLY`** (visible to the creator alone) and
   are capped at ~5 test users per day.

### X / Twitter

1. Create a project + app in the X developer portal with **API v2** access,
   enable **OAuth 2.0** (confidential client), set the Clerk redirect URL.
2. Note: **posting requires a paid API tier.** The free tier's write quota is
   tiny (~a handful of posts/day, app-wide) and is unusable for a product;
   Basic or above is effectively required before enabling X as a publish
   target.

### Meta / Instagram (first-party connect flow, not Clerk)

1. Create a Meta app of type **Business**, add the **Instagram** product with
   **Business Login for Instagram**.
2. Permissions: `instagram_business_basic` and
   `instagram_business_content_publish`.
3. OAuth redirect URI: `<public API base URL>/api/connect/instagram/callback`
   (e.g. `https://vidclipper.example.com/api/connect/instagram/callback`).
   Must exactly match `INSTAGRAM_REDIRECT_URI`.
4. **App review** for the publish permission takes roughly **2–4 weeks**.
   Before approval only app-role users (admins/developers/testers) can
   connect.
5. End users must have an **Instagram Business or Creator account linked to a
   Facebook Page** — personal accounts cannot publish via the API. Surface
   this in support docs; it is the most common connect failure.

## 3. Environment variables / secrets

### AWS (Terraform + Secrets Manager)

Terraform (`infra/terraform`) creates empty secret containers; set the values
out-of-band so they never enter Terraform state:

```bash
aws secretsmanager put-secret-value \
  --secret-id vidclipper-prod/clerk-secret-key --secret-string 'sk_live_...'
aws secretsmanager put-secret-value \
  --secret-id vidclipper-prod/instagram-app-secret --secret-string '<meta app secret>'
```

| Config | Mechanism | Goes to |
| --- | --- | --- |
| `CLERK_SECRET_KEY` | Secrets Manager `<name>/clerk-secret-key` | api + worker |
| `INSTAGRAM_APP_SECRET` | Secrets Manager `<name>/instagram-app-secret` | api only |
| `INSTAGRAM_APP_ID` | Terraform var `instagram_app_id` → plain env | api only |
| `INSTAGRAM_REDIRECT_URI` | derived: `<public base URL>/api/connect/instagram/callback` | api only |
| `FRONTEND_BASE_URL` | derived: public base URL | api only |

ECS tasks fail to start if a referenced secret has no value, so **put both
secret values before the first deploy that ships publishing** (a placeholder
string is fine until real credentials exist).

### Local dev (docker-compose / .env)

All optional — compose defaults keep everything working with none of them set
(auth and publishing simply stay disabled):

```bash
export CLERK_SECRET_KEY=sk_test_...
export INSTAGRAM_APP_ID=...
export INSTAGRAM_APP_SECRET=...
# defaults already point at localhost:
# INSTAGRAM_REDIRECT_URI=http://localhost:8000/api/connect/instagram/callback
# FRONTEND_BASE_URL=http://localhost:3000
```

Use Clerk **development instance** keys (`sk_test_...`) locally; Meta apps in
**development mode** accept app-role users at localhost redirect URIs.

## 4. What works before review vs. after

| Provider | In dev (no review) | Needs review/audit for |
| --- | --- | --- |
| Google/YouTube | Sign-in + uploads for consent-screen test users, **locked private** | Google verification of `youtube.upload` → public uploads, no warning screen |
| TikTok | Sign-in + `SELF_ONLY` posts, ~5 test users/day | Content Posting audit → public posts, unlimited users |
| X | Sign-in; a few test posts on free tier | Paid API tier (Basic+) for real posting volume |
| Kick | Sign-in/linking (full functionality) | Nothing — no upload API exists |
| Instagram | App-role users only (Business/Creator accounts) | Meta app review (2–4 wks) → any Business/Creator user |
| Clerk itself | Dev instance with shared or custom credentials | Production instance requires custom credentials per provider |

Practical order: wire custom credentials and scopes for everything first so
sign-in and dev-mode publishing are testable end-to-end, then submit the
Google verification, TikTok audit, and Meta review in parallel — they are the
long poles.
