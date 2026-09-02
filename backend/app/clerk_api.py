"""Minimal Clerk Backend API client.

Used to read a user's connected social accounts and to fetch a fresh OAuth
access token for a given provider. Clerk transparently refreshes the token
(exchanging a stored refresh token) when we request it, so publishers always
get a usable token or a clear "reconnect required" failure.

Docs: GET /users/{id}, GET /users/{id}/oauth_access_tokens/{provider}
"""

from dataclasses import dataclass

import httpx

from app.config import get_settings


class ClerkError(RuntimeError):
    pass


class ClerkNotConfiguredError(ClerkError):
    pass


class OAuthTokenUnavailableError(ClerkError):
    """No usable token for the provider — the user must (re)connect it."""


@dataclass(frozen=True)
class ExternalAccount:
    provider: str  # normalized, e.g. "google", "tiktok", "x", "twitch"
    provider_user_id: str | None
    username: str | None
    email: str | None
    approved_scopes: str  # space/comma-separated scope string from Clerk


def _client() -> httpx.Client:
    settings = get_settings()
    if not settings.clerk_secret_key:
        raise ClerkNotConfiguredError("CLERK_SECRET_KEY is not set")
    return httpx.Client(
        base_url=settings.clerk_api_base_url,
        headers={"Authorization": f"Bearer {settings.clerk_secret_key}"},
        timeout=15.0,
    )


def _normalize_provider(raw: str) -> str:
    """Clerk reports providers like "oauth_google" / "oauth_custom_kick"."""
    return raw.removeprefix("oauth_").removeprefix("custom_")


def get_external_accounts(clerk_user_id: str) -> list[ExternalAccount]:
    with _client() as client:
        resp = client.get(f"/users/{clerk_user_id}")
    if resp.status_code != 200:
        raise ClerkError(f"Clerk get user failed: {resp.status_code}")
    data = resp.json()
    accounts: list[ExternalAccount] = []
    for ea in data.get("external_accounts", []):
        provider = _normalize_provider(ea.get("provider", ""))
        accounts.append(
            ExternalAccount(
                provider=provider,
                provider_user_id=ea.get("provider_user_id"),
                username=ea.get("username") or ea.get("first_name"),
                email=ea.get("email_address"),
                approved_scopes=ea.get("approved_scopes", "") or "",
            )
        )
    return accounts


def get_oauth_token(clerk_user_id: str, provider: str) -> str:
    """Fresh OAuth access token for a Clerk-managed provider.

    `provider` is the bare name ("google", "tiktok", "x"); Clerk's endpoint
    wants the "oauth_"/"oauth_custom_" prefix.
    """
    settings = get_settings()
    prefixed = provider if provider.startswith("oauth_") else f"oauth_{provider}"
    with _client() as client:
        resp = client.get(f"/users/{clerk_user_id}/oauth_access_tokens/{prefixed}")
    if resp.status_code != 200:
        raise OAuthTokenUnavailableError(
            f"No {provider} token for user (status {resp.status_code})"
        )
    payload = resp.json()
    tokens = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not tokens:
        raise OAuthTokenUnavailableError(f"No {provider} token for user")
    token = tokens[0].get("token")
    if not token:
        raise OAuthTokenUnavailableError(f"No {provider} token for user")
    return token
