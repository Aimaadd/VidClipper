"""OAuth connect flows for publish targets (YouTube, TikTok, X, Instagram).

You connect each platform once; tokens land in
platform_connections (see app.routes.connections). Everything here is
stateless on the server:

- state = base64url(json{t, exp, nonce}) + "." + HMAC-SHA256 signature, so
  the callback can trust it without a session. The nonce is also set as an
  HttpOnly cookie on the API origin and must match at the callback, which
  binds a state to the browser that started the flow (a leaked state URL
  cannot be replayed from elsewhere).
- The PKCE verifier (required by X) is HMAC(key, nonce): recomputable at the
  callback but never present in a URL, so an intercepted redirect (code +
  state) is not enough to redeem the code.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from dataclasses import dataclass

import httpx

from app.config import Settings, get_settings
from app.models import PublishTarget

STATE_TTL_SECONDS = 600
_HTTP_TIMEOUT = 20.0


class OAuthError(RuntimeError):
    """A connect/refresh step failed; the message is safe to show the owner."""


class OAuthNotConfiguredError(OAuthError):
    pass


@dataclass(frozen=True)
class TokenGrant:
    access_token: str
    refresh_token: str | None = None
    expires_in: int | None = None
    scope: str | None = None
    account_id: str | None = None
    username: str | None = None


@dataclass(frozen=True)
class _Provider:
    authorize_url: str
    token_url: str
    scopes: tuple[str, ...]
    scope_separator: str
    # Substring that must appear in the granted scope for publishing to work.
    publish_scope: str
    client_id_param: str = "client_id"
    pkce: bool = False
    extra_authorize_params: tuple[tuple[str, str], ...] = ()


_PROVIDERS: dict[PublishTarget, _Provider] = {
    PublishTarget.youtube: _Provider(
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scopes=("https://www.googleapis.com/auth/youtube.upload",),
        scope_separator=" ",
        publish_scope="youtube.upload",
        # Offline + consent so Google always returns a refresh token.
        extra_authorize_params=(("access_type", "offline"), ("prompt", "consent")),
    ),
    PublishTarget.tiktok: _Provider(
        authorize_url="https://www.tiktok.com/v2/auth/authorize/",
        token_url="https://open.tiktokapis.com/v2/oauth/token/",
        scopes=("user.info.basic", "video.publish"),
        scope_separator=",",
        publish_scope="video.publish",
        client_id_param="client_key",
    ),
    PublishTarget.x: _Provider(
        authorize_url="https://x.com/i/oauth2/authorize",
        token_url="https://api.x.com/2/oauth2/token",
        scopes=("tweet.read", "tweet.write", "users.read", "media.write", "offline.access"),
        scope_separator=" ",
        publish_scope="tweet.write",
        pkce=True,
    ),
    PublishTarget.instagram: _Provider(
        authorize_url="https://www.instagram.com/oauth/authorize",
        token_url="https://api.instagram.com/oauth/access_token",
        scopes=("instagram_business_basic", "instagram_business_content_publish"),
        scope_separator=",",
        publish_scope="instagram_business_content_publish",
    ),
}

_IG_GRAPH = "https://graph.instagram.com"


def _client() -> httpx.Client:
    return httpx.Client(timeout=_HTTP_TIMEOUT)


def credentials(target: PublishTarget, settings: Settings | None = None) -> tuple[str | None, str | None]:
    s = settings or get_settings()
    return {
        PublishTarget.youtube: (s.google_client_id, s.google_client_secret),
        PublishTarget.tiktok: (s.tiktok_client_key, s.tiktok_client_secret),
        PublishTarget.x: (s.x_client_id, s.x_client_secret),
        PublishTarget.instagram: (s.instagram_app_id, s.instagram_app_secret),
    }[target]


def is_configured(target: PublishTarget, settings: Settings | None = None) -> bool:
    client_id, client_secret = credentials(target, settings)
    return bool(client_id and client_secret)


def can_publish_with(target: PublishTarget, granted_scope: str | None) -> bool:
    return _PROVIDERS[target].publish_scope in (granted_scope or "")


def redirect_uri(target: PublishTarget, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    return f"{s.api_public_url.rstrip('/')}/api/connect/{target.value}/callback"


def _require_credentials(target: PublishTarget, settings: Settings) -> tuple[str, str]:
    client_id, client_secret = credentials(target, settings)
    if not (client_id and client_secret):
        raise OAuthNotConfiguredError(f"{target.value} is not configured on this instance")
    return client_id, client_secret


# ---- Signed state + derived PKCE ----


def _signing_key(target: PublishTarget, settings: Settings) -> bytes:
    if settings.state_signing_secret:
        return settings.state_signing_secret.encode()
    return _require_credentials(target, settings)[1].encode()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _sign(key: bytes, message: bytes) -> str:
    return _b64url(hmac.new(key, message, hashlib.sha256).digest())


def make_state(
    target: PublishTarget, key: bytes, *, ttl_seconds: int = STATE_TTL_SECONDS
) -> tuple[str, str]:
    """Return (state, nonce)."""
    nonce = secrets.token_urlsafe(16)
    payload = {"t": target.value, "exp": int(time.time()) + ttl_seconds, "nonce": nonce}
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_sign(key, body.encode())}", nonce


def verify_state(state: str, key: bytes, target: PublishTarget) -> str:
    """Return the nonce of a valid, unexpired state issued for `target`."""
    body, sep, sig = state.rpartition(".")
    if not sep or not body or not hmac.compare_digest(sig, _sign(key, body.encode())):
        raise OAuthError("Invalid OAuth state")
    try:
        payload = json.loads(_b64url_decode(body))
    except ValueError as exc:
        raise OAuthError("Invalid OAuth state") from exc
    if not isinstance(payload, dict):
        raise OAuthError("Invalid OAuth state")
    nonce, exp = payload.get("nonce"), payload.get("exp")
    if payload.get("t") != target.value or not isinstance(nonce, str) or not isinstance(exp, int):
        raise OAuthError("Invalid OAuth state")
    if time.time() > exp:
        raise OAuthError("OAuth state expired; start the connection again")
    return nonce


def pkce_verifier(key: bytes, nonce: str) -> str:
    return _sign(key, f"pkce:{nonce}".encode())


def _pkce_challenge(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode()).digest())


# ---- Flow ----


def authorization_url(target: PublishTarget, settings: Settings | None = None) -> tuple[str, str]:
    """Return (provider authorize URL, nonce to bind to the browser)."""
    s = settings or get_settings()
    provider = _PROVIDERS[target]
    client_id, _ = _require_credentials(target, s)
    key = _signing_key(target, s)
    state, nonce = make_state(target, key)
    params = {
        provider.client_id_param: client_id,
        "redirect_uri": redirect_uri(target, s),
        "response_type": "code",
        "scope": provider.scope_separator.join(provider.scopes),
        "state": state,
        **dict(provider.extra_authorize_params),
    }
    if provider.pkce:
        params["code_challenge"] = _pkce_challenge(pkce_verifier(key, nonce))
        params["code_challenge_method"] = "S256"
    return f"{provider.authorize_url}?{urllib.parse.urlencode(params)}", nonce


def exchange_code(
    target: PublishTarget,
    code: str,
    state: str,
    browser_nonce: str | None,
    settings: Settings | None = None,
) -> TokenGrant:
    s = settings or get_settings()
    provider = _PROVIDERS[target]
    client_id, client_secret = _require_credentials(target, s)
    key = _signing_key(target, s)
    nonce = verify_state(state, key, target)
    if not browser_nonce or not hmac.compare_digest(nonce, browser_nonce):
        raise OAuthError("OAuth flow was started in another browser; start it again")

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(target, s),
    }
    auth = None
    if target == PublishTarget.x:
        # Confidential client: HTTP Basic client auth, client_id in the body.
        data |= {"client_id": client_id, "code_verifier": pkce_verifier(key, nonce)}
        auth = (client_id, client_secret)
    else:
        data |= {provider.client_id_param: client_id, "client_secret": client_secret}

    with _client() as client:
        resp = client.post(
            provider.token_url, data=data, auth=auth, headers={"Accept": "application/json"}
        )
        if resp.status_code != 200:
            raise OAuthError(f"{target.value} rejected the authorization (status {resp.status_code})")
        payload = _json(resp, target)
        if target == PublishTarget.instagram:
            return _finish_instagram(client, payload, client_secret)
        grant = _grant_from_payload(payload)
        return _with_profile(client, target, grant, payload)


def _json(resp: httpx.Response, target: PublishTarget) -> dict:
    try:
        payload = resp.json()
    except ValueError as exc:
        raise OAuthError(f"{target.value} returned an unreadable response") from exc
    if not isinstance(payload, dict):
        raise OAuthError(f"{target.value} returned an unexpected response")
    return payload


def _grant_from_payload(payload: dict, *, previous_refresh: str | None = None) -> TokenGrant:
    access = payload.get("access_token")
    if not access:
        raise OAuthError("Provider returned no access token")
    expires_in = int(payload.get("expires_in", 0) or 0) or None
    return TokenGrant(
        access_token=access,
        refresh_token=payload.get("refresh_token") or previous_refresh,
        expires_in=expires_in,
        scope=payload.get("scope"),
    )


def _with_profile(client: httpx.Client, target: PublishTarget, grant: TokenGrant, payload: dict) -> TokenGrant:
    """Best-effort account id/username for display; never fails the connect."""
    headers = {"Authorization": f"Bearer {grant.access_token}"}
    account_id = username = None
    try:
        if target == PublishTarget.tiktok:
            account_id = payload.get("open_id")
            r = client.get(
                "https://open.tiktokapis.com/v2/user/info/",
                params={"fields": "open_id,display_name"},
                headers=headers,
            )
            if r.status_code == 200:
                username = r.json().get("data", {}).get("user", {}).get("display_name")
        elif target == PublishTarget.x:
            r = client.get("https://api.x.com/2/users/me", headers=headers)
            if r.status_code == 200:
                data = r.json().get("data", {})
                account_id, username = data.get("id"), data.get("username")
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return TokenGrant(
        access_token=grant.access_token,
        refresh_token=grant.refresh_token,
        expires_in=grant.expires_in,
        scope=grant.scope,
        account_id=account_id,
        username=username,
    )


def _finish_instagram(client: httpx.Client, short: dict, client_secret: str) -> TokenGrant:
    # Instagram Login answers {"data": [{access_token, user_id, permissions}]};
    # older responses put the fields at the top level.
    data = short.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        short = data[0]
    short_token = short.get("access_token")
    if not short_token:
        raise OAuthError("Instagram returned no access token")
    # Exchange the 1-hour token for a long-lived (~60 day) one.
    long_resp = client.get(
        f"{_IG_GRAPH}/access_token",
        params={
            "grant_type": "ig_exchange_token",
            "client_secret": client_secret,
            "access_token": short_token,
        },
    )
    # The short-lived token expires within the hour; storing it would make
    # every later publish fail with an opaque 401.
    if long_resp.status_code != 200:
        raise OAuthError("Instagram did not issue a long-lived token")
    long = _json(long_resp, PublishTarget.instagram)
    access_token = long.get("access_token")
    if not access_token:
        raise OAuthError("Instagram did not issue a long-lived token")
    username = None
    try:
        profile = client.get(
            f"{_IG_GRAPH}/me", params={"fields": "user_id,username", "access_token": access_token}
        )
        if profile.status_code == 200:
            username = profile.json().get("username")
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    # Granted permissions come as a list or a comma-separated string; an
    # unknown shape means "not proven", so can_publish stays false.
    granted = short.get("permissions")
    if isinstance(granted, list):
        scope = ",".join(str(p) for p in granted)
    elif isinstance(granted, str):
        scope = granted
    else:
        scope = ""
    return TokenGrant(
        access_token=access_token,
        expires_in=int(long.get("expires_in", 0) or 0) or None,
        scope=scope,
        account_id=str(short.get("user_id", "")) or None,
        username=username,
    )


def refresh(target: PublishTarget, refresh_token: str, settings: Settings | None = None) -> TokenGrant:
    """Exchange a refresh token for a fresh access token.

    Raises OAuthNotConfiguredError/OAuthError when the provider rejects it
    (the owner must reconnect) and httpx.HTTPError on transport failures.
    """
    s = settings or get_settings()
    provider = _PROVIDERS[target]
    client_id, client_secret = _require_credentials(target, s)
    data = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    auth = None
    if target == PublishTarget.x:
        data |= {"client_id": client_id}
        auth = (client_id, client_secret)
    else:
        data |= {provider.client_id_param: client_id, "client_secret": client_secret}
    with _client() as client:
        resp = client.post(
            provider.token_url, data=data, auth=auth, headers={"Accept": "application/json"}
        )
    if resp.status_code != 200:
        raise OAuthError(f"{target.value} token refresh rejected (status {resp.status_code})")
    return _grant_from_payload(_json(resp, target), previous_refresh=refresh_token)
