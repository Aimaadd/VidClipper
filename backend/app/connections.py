"""Read and refresh linked-provider OAuth tokens from Better Auth's tables.

Better Auth (in the Next.js app) stores each linked social account in the
`account` table of our shared Postgres, with plaintext tokens (its
encryptOAuthTokens option is left off). This module reads those rows and
refreshes expired access tokens via each provider's token endpoint using our
OAuth client credentials, so the publish worker always has a usable token or
a clear "reconnect required" error.

Access is via SQLAlchemy Core over quoted camelCase identifiers so the same
queries work on Postgres (prod) and SQLite (tests).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings

logger = logging.getLogger(__name__)

# Skew: refresh a little before actual expiry.
_EXPIRY_SKEW = timedelta(seconds=60)


class ConnectionsError(RuntimeError):
    pass


class OAuthTokenUnavailableError(ConnectionsError):
    """No usable token for the provider — the user must (re)connect it."""


@dataclass(frozen=True)
class LinkedAccount:
    provider: str  # Better Auth providerId, e.g. "google", "tiktok", "twitter"
    account_id: str | None
    scope: str


def _as_utc(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def get_linked_accounts(db: Session, auth_user_id: str) -> list[LinkedAccount]:
    """Every social account linked to the Better Auth user. Degrades to an
    empty list if the Better Auth tables don't exist yet (local dev)."""
    try:
        rows = db.execute(
            text(
                'SELECT "providerId", "accountId", "scope" '
                'FROM "account" WHERE "userId" = :uid'
            ),
            {"uid": auth_user_id},
        ).all()
    except Exception:
        # A failed statement aborts the whole transaction on Postgres, so roll
        # back before returning — otherwise the caller's next query (e.g. the
        # Instagram PlatformConnection lookup) fails and 500s the endpoint.
        db.rollback()
        logger.info("Better Auth account table unavailable; reporting no linked accounts")
        return []
    return [
        LinkedAccount(provider=r[0], account_id=r[1], scope=r[2] or "")
        for r in rows
    ]


_REFRESH_ENDPOINTS = {
    "google": "https://oauth2.googleapis.com/token",
    "tiktok": "https://open.tiktokapis.com/v2/oauth/token/",
    "twitter": "https://api.x.com/2/oauth2/token",
}


def _provider_credentials(provider: str) -> tuple[str | None, str | None]:
    s = get_settings()
    if provider == "google":
        return s.google_client_id, s.google_client_secret
    if provider == "tiktok":
        return s.tiktok_client_key, s.tiktok_client_secret
    if provider == "twitter":
        return s.x_client_id, s.x_client_secret
    return None, None


def _refresh_token(provider: str, refresh_token: str) -> dict:
    """Exchange a refresh token for a fresh access token. Returns the raw
    provider payload (access_token, expires_in, maybe refresh_token)."""
    client_id, client_secret = _provider_credentials(provider)
    url = _REFRESH_ENDPOINTS.get(provider)
    if not (url and client_id and client_secret):
        raise OAuthTokenUnavailableError(f"{provider} token refresh is not configured")

    data = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    headers = {"Accept": "application/json"}
    auth = None
    if provider == "google":
        data |= {"client_id": client_id, "client_secret": client_secret}
    elif provider == "tiktok":
        data |= {"client_key": client_id, "client_secret": client_secret}
    elif provider == "twitter":
        # Confidential client: HTTP Basic client auth, client_id in the body.
        data |= {"client_id": client_id}
        auth = (client_id, client_secret)

    try:
        resp = httpx.post(url, data=data, headers=headers, auth=auth, timeout=20.0)
    except httpx.HTTPError as exc:
        raise ConnectionsError(f"{provider} token refresh request failed: {exc}") from exc
    if resp.status_code != 200:
        raise OAuthTokenUnavailableError(
            f"{provider} token refresh rejected (status {resp.status_code})"
        )
    return resp.json()


def get_access_token(db: Session, auth_user_id: str, provider: str) -> str:
    """Fresh access token for the user's linked provider account.

    Refreshes and persists a new token when the stored one is expired. Raises
    OAuthTokenUnavailableError when there is no linked account or no way to
    obtain a valid token (the user must reconnect).
    """
    row = db.execute(
        text(
            'SELECT "accessToken", "refreshToken", "accessTokenExpiresAt" '
            'FROM "account" WHERE "userId" = :uid AND "providerId" = :pid '
            "LIMIT 1"
        ),
        {"uid": auth_user_id, "pid": provider},
    ).first()
    if row is None:
        raise OAuthTokenUnavailableError(f"No {provider} connection")

    access_token, refresh_token, expires_at = row[0], row[1], _as_utc(row[2])
    now = datetime.now(timezone.utc)
    expired = expires_at is not None and expires_at - _EXPIRY_SKEW <= now

    if access_token and not expired:
        return access_token
    if not refresh_token:
        if access_token:
            return access_token  # non-expiring token (no refresh available)
        raise OAuthTokenUnavailableError(f"No usable {provider} token")

    payload = _refresh_token(provider, refresh_token)
    new_access = payload.get("access_token")
    if not new_access:
        raise OAuthTokenUnavailableError(f"{provider} returned no access token")
    new_refresh = payload.get("refresh_token", refresh_token)
    expires_in = int(payload.get("expires_in", 0) or 0)
    new_expiry = now + timedelta(seconds=expires_in) if expires_in else None

    db.execute(
        text(
            'UPDATE "account" SET "accessToken" = :at, "refreshToken" = :rt, '
            '"accessTokenExpiresAt" = :exp '
            'WHERE "userId" = :uid AND "providerId" = :pid'
        ),
        {
            "at": new_access,
            "rt": new_refresh,
            "exp": new_expiry,
            "uid": auth_user_id,
            "pid": provider,
        },
    )
    db.commit()
    return new_access
