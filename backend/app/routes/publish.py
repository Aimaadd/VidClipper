"""Connections and publish-to-platform endpoints."""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.aws import enqueue_publish_job
from app.auth import get_current_user
from app.connections import get_linked_accounts
from app.config import get_settings
from app.db import get_db
from app.models import (
    AUTH_PROVIDER_FOR_TARGET,
    ClipJob,
    ClipStatus,
    PlatformConnection,
    PublishJob,
    PublishTarget,
    User,
)
from app.ratelimit import SlidingWindowLimiter, rate_limited
from app.routes.clips import _is_expired
from app.schemas import ConnectionOut, PublishCreateRequest, PublishJobOut

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["publish"])

_publish_limiter = SlidingWindowLimiter(window_seconds=3600)

# Substring that must appear in a provider's approved scopes for publishing.
_REQUIRED_SCOPE = {
    PublishTarget.youtube: "youtube.upload",
    PublishTarget.tiktok: "video.publish",
    PublishTarget.x: "tweet.write",
}

# Default visibility when the client doesn't specify one. TikTok's only
# always-safe default (unaudited apps) is SELF_ONLY; the client should present
# the creator_info options and override this.
_DEFAULT_PRIVACY = {
    PublishTarget.youtube: "private",
    PublishTarget.tiktok: "SELF_ONLY",
    PublishTarget.x: "public",
    PublishTarget.instagram: "public",
}


def _scope_has(approved: str, needle: str) -> bool:
    return needle in (approved or "")


def _connections_for_user(db: Session, user: User) -> list[ConnectionOut]:
    # Better Auth-managed providers (Google/TikTok/X = twitter). Reads the
    # linked accounts from the shared Postgres; degrades to "not connected"
    # if the Better Auth tables aren't present yet (local dev).
    by_provider = {acct.provider: acct for acct in get_linked_accounts(db, user.auth_user_id)}

    out: list[ConnectionOut] = []
    for target in (PublishTarget.youtube, PublishTarget.tiktok, PublishTarget.x):
        provider = AUTH_PROVIDER_FOR_TARGET[target]
        acct = by_provider.get(provider)
        connected = acct is not None
        can_publish = connected and _scope_has(acct.scope, _REQUIRED_SCOPE[target])
        out.append(
            ConnectionOut(
                target=target,
                connected=connected,
                can_publish=can_publish,
                username=None,
            )
        )

    # Instagram: first-party connection row.
    ig = db.scalar(
        select(PlatformConnection).where(
            PlatformConnection.user_id == user.id,
            PlatformConnection.platform == "instagram",
        )
    )
    out.append(
        ConnectionOut(
            target=PublishTarget.instagram,
            connected=ig is not None,
            can_publish=ig is not None,
            username=ig.external_username if ig else None,
        )
    )
    return out


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> list[ConnectionOut]:
    return _connections_for_user(db, user)


@router.post(
    "/clips/{clip_id}/publish", response_model=list[PublishJobOut], status_code=201
)
def publish_clip(
    clip_id: str,
    body: PublishCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[PublishJobOut]:
    settings = get_settings()

    retry_after = _publish_limiter.check(
        f"publish:user:{user.id}", settings.rate_limit_publish_per_hour
    )
    if retry_after is not None:
        raise rate_limited(retry_after)

    clip = db.get(ClipJob, clip_id)
    if clip is None or clip.user_id != user.id:
        # 404 (not 403) so ids of others' clips aren't confirmable.
        raise HTTPException(status_code=404, detail="Clip not found")
    if clip.status != ClipStatus.completed or _is_expired(clip):
        raise HTTPException(status_code=409, detail="Clip is not available to publish")

    active = db.scalar(
        select(func.count())
        .select_from(PublishJob)
        .where(
            PublishJob.user_id == user.id,
            PublishJob.status.in_([ClipStatus.queued, ClipStatus.processing]),
        )
    )
    targets = [t.target for t in body.targets]
    if len(set(targets)) != len(targets):
        raise HTTPException(status_code=422, detail="Duplicate target in request")
    if active + len(targets) > settings.max_active_publish_jobs_per_user:
        raise HTTPException(
            status_code=429,
            detail="Too many publishes in progress; wait for some to finish",
            headers={"Retry-After": "30"},
        )

    jobs: list[PublishJob] = []
    for t in body.targets:
        job = PublishJob(
            clip_id=clip.id,
            user_id=user.id,
            target=t.target,
            title=t.title,
            caption=t.caption,
            privacy=t.privacy or _DEFAULT_PRIVACY[t.target],
        )
        db.add(job)
        jobs.append(job)
    db.commit()

    for job in jobs:
        db.refresh(job)
        enqueue_publish_job(job.id)
    return [PublishJobOut.model_validate(j) for j in jobs]


@router.get("/clips/{clip_id}/publishes", response_model=list[PublishJobOut])
def list_clip_publishes(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[PublishJobOut]:
    clip = db.get(ClipJob, clip_id)
    if clip is None or clip.user_id != user.id:
        raise HTTPException(status_code=404, detail="Clip not found")
    jobs = db.scalars(
        select(PublishJob)
        .where(PublishJob.clip_id == clip_id, PublishJob.user_id == user.id)
        .order_by(PublishJob.created_at.desc())
    ).all()
    return [PublishJobOut.model_validate(j) for j in jobs]


# ---- Instagram first-party connect (Business Login) ----

_IG_AUTH_URL = "https://www.instagram.com/oauth/authorize"
_IG_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
_IG_GRAPH = "https://graph.instagram.com"
_IG_SCOPES = "instagram_business_basic,instagram_business_content_publish"
# The signed state param below is what ties the callback to the user; this
# cookie is only a same-site defense-in-depth check (it is not sent on
# cross-site deployments where the API and frontend are different sites).
_IG_STATE_COOKIE = "ig_oauth_state"
_IG_STATE_TTL_SECONDS = 600


def _require_ig_config():
    settings = get_settings()
    if not (settings.instagram_app_id and settings.instagram_app_secret and settings.instagram_redirect_uri):
        raise HTTPException(status_code=503, detail="Instagram integration is not configured")
    return settings


# ---- Signed OAuth state (HMAC, no server-side session) ----
# state = base64url(json{user_id, exp, nonce}) + "." + base64url(HMAC-SHA256).
# The callback authenticates the user from the signature alone, so the flow
# survives cross-site deployments where the state cookie is never sent.


def _state_key(settings) -> bytes:
    secret = settings.state_signing_secret or settings.instagram_app_secret
    return secret.encode()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def make_signed_state(
    user_id: str, key: bytes, *, ttl_seconds: int = _IG_STATE_TTL_SECONDS
) -> str:
    payload = {
        "user_id": user_id,
        "exp": int(time.time()) + ttl_seconds,
        "nonce": secrets.token_urlsafe(8),
    }
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64url(hmac.new(key, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_signed_state(state: str, key: bytes) -> str:
    """Return the user_id from a valid state; 400 on tamper/garbage/expiry."""
    body, sep, sig = state.rpartition(".")
    if not sep or not body:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    expected = _b64url(hmac.new(key, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    try:
        payload = json.loads(_b64url_decode(body))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid OAuth state") from exc
    user_id = payload.get("user_id") if isinstance(payload, dict) else None
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(user_id, str) or not isinstance(exp, int):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    if time.time() > exp:
        raise HTTPException(status_code=400, detail="OAuth state expired")
    return user_id


@router.get("/connect/instagram")
def connect_instagram(user: User = Depends(get_current_user)):
    settings = _require_ig_config()
    state = make_signed_state(user.id, _state_key(settings))
    params = {
        "client_id": settings.instagram_app_id,
        "redirect_uri": settings.instagram_redirect_uri,
        "response_type": "code",
        "scope": _IG_SCOPES,
        "state": state,
    }
    resp = RedirectResponse(f"{_IG_AUTH_URL}?{urllib.parse.urlencode(params)}")
    resp.set_cookie(
        _IG_STATE_COOKIE, state, max_age=600, httponly=True, secure=True, samesite="lax"
    )
    return resp


@router.get("/connect/instagram/callback")
def instagram_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    db: Session = Depends(get_db),
):
    settings = _require_ig_config()
    # The signature (not the cookie) authenticates the user: verify + expiry
    # check, then extract user_id. The cookie is an optional extra check —
    # enforced when the browser sent it (same-site), never required.
    user_id = verify_signed_state(state, _state_key(settings))
    cookie_state = request.cookies.get(_IG_STATE_COOKIE)
    if cookie_state is not None and cookie_state != state:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=400, detail="Unknown user in state")

    with httpx.Client(timeout=20.0) as client:
        token_resp = client.post(
            _IG_TOKEN_URL,
            data={
                "client_id": settings.instagram_app_id,
                "client_secret": settings.instagram_app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": settings.instagram_redirect_uri,
                "code": code,
            },
        )
        if token_resp.status_code != 200:
            raise HTTPException(status_code=400, detail="Instagram token exchange failed")
        short = token_resp.json()
        short_token = short.get("access_token")
        ig_user_id = str(short.get("user_id", ""))

        # Exchange for a long-lived (~60 day) token.
        long_resp = client.get(
            f"{_IG_GRAPH}/access_token",
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": settings.instagram_app_secret,
                "access_token": short_token,
            },
        )
        long = long_resp.json() if long_resp.status_code == 200 else {}
        access_token = long.get("access_token", short_token)
        expires_in = int(long.get("expires_in", 0) or 0)
        profile = client.get(
            f"{_IG_GRAPH}/me",
            params={"fields": "user_id,username", "access_token": access_token},
        )
        username = profile.json().get("username") if profile.status_code == 200 else None

    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=expires_in) if expires_in else None
    )
    conn = db.scalar(
        select(PlatformConnection).where(
            PlatformConnection.user_id == user_id,
            PlatformConnection.platform == "instagram",
        )
    )
    if conn is None:
        conn = PlatformConnection(user_id=user_id, platform="instagram")
        db.add(conn)
    conn.access_token = access_token
    conn.token_expires_at = expires_at
    conn.external_account_id = ig_user_id
    conn.external_username = username
    db.commit()

    resp = RedirectResponse(f"{settings.frontend_base_url.rstrip('/')}/?connected=instagram")
    resp.delete_cookie(_IG_STATE_COOKIE)
    return resp


@router.delete("/connections/instagram", status_code=204)
def disconnect_instagram(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> None:
    conn = db.scalar(
        select(PlatformConnection).where(
            PlatformConnection.user_id == user.id,
            PlatformConnection.platform == "instagram",
        )
    )
    if conn is not None:
        db.delete(conn)
        db.commit()
