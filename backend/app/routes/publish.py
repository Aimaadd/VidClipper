"""Connections and publish-to-platform endpoints."""

import logging
import secrets
import urllib.parse
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.aws import enqueue_publish_job
from app.auth import get_current_user
from app.clerk_api import ClerkError, ClerkNotConfiguredError, get_external_accounts
from app.config import get_settings
from app.db import get_db
from app.models import (
    CLERK_PROVIDER_FOR_TARGET,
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
    # Clerk-managed providers (Google/TikTok/X). Degrade gracefully when the
    # backend secret isn't configured (local dev) — everything shows as not
    # connected rather than erroring the whole dialog.
    by_provider: dict[str, object] = {}
    try:
        for acct in get_external_accounts(user.clerk_user_id):
            by_provider[acct.provider] = acct
    except (ClerkNotConfiguredError, ClerkError):
        logger.info("Clerk external accounts unavailable; reporting native targets disconnected")

    out: list[ConnectionOut] = []
    for target in (PublishTarget.youtube, PublishTarget.tiktok, PublishTarget.x):
        provider = CLERK_PROVIDER_FOR_TARGET[target]
        acct = by_provider.get(provider)
        connected = acct is not None
        can_publish = connected and _scope_has(
            getattr(acct, "approved_scopes", ""), _REQUIRED_SCOPE[target]
        )
        out.append(
            ConnectionOut(
                target=target,
                connected=connected,
                can_publish=can_publish,
                username=getattr(acct, "username", None) if acct else None,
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
# Signed state cookie so the callback can tie the redirect back to the user
# without server-side session storage.
_IG_STATE_COOKIE = "ig_oauth_state"


def _require_ig_config():
    settings = get_settings()
    if not (settings.instagram_app_id and settings.instagram_app_secret and settings.instagram_redirect_uri):
        raise HTTPException(status_code=503, detail="Instagram integration is not configured")
    return settings


@router.get("/connect/instagram")
def connect_instagram(user: User = Depends(get_current_user)):
    settings = _require_ig_config()
    state = f"{user.id}:{secrets.token_urlsafe(16)}"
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
    if request.cookies.get(_IG_STATE_COOKIE) != state:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    user_id = state.split(":", 1)[0]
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
