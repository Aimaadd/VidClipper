"""Connect publish targets (OAuth) and list their state."""

import logging
import urllib.parse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import oauth
from app.config import get_settings
from app.connections import delete_connection, save_grant
from app.db import get_db
from app.models import PlatformConnection, PublishTarget
from app.schemas import ConnectionOut

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["connections"])

# Binds a signed state to the browser that started the flow. Set and read on
# the API origin only (both requests are top-level navigations to the API),
# so SameSite=Lax is sent on the provider's redirect back.
_NONCE_COOKIE = "vc_oauth_nonce"


def _back_to_frontend(**params: str) -> RedirectResponse:
    base = get_settings().frontend_base_url.rstrip("/")
    resp = RedirectResponse(f"{base}/accounts?{urllib.parse.urlencode(params)}")
    resp.delete_cookie(_NONCE_COOKIE, path="/api/connect")
    return resp


@router.get("/connections", response_model=list[ConnectionOut])
def list_connections(db: Session = Depends(get_db)) -> list[ConnectionOut]:
    rows = {c.platform: c for c in db.scalars(select(PlatformConnection)).all()}
    out = []
    for target in PublishTarget:
        conn = rows.get(target.value)
        out.append(
            ConnectionOut(
                target=target,
                configured=oauth.is_configured(target),
                redirect_uri=oauth.redirect_uri(target),
                connected=conn is not None,
                can_publish=conn is not None and oauth.can_publish_with(target, conn.scope),
                username=conn.external_username if conn else None,
            )
        )
    return out


@router.get("/connect/{target}")
def connect(target: PublishTarget) -> RedirectResponse:
    try:
        url, nonce = oauth.authorization_url(target)
    except oauth.OAuthNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    resp = RedirectResponse(url)
    resp.set_cookie(
        _NONCE_COOKIE,
        nonce,
        max_age=oauth.STATE_TTL_SECONDS,
        path="/api/connect",
        httponly=True,
        secure=get_settings().api_public_url.startswith("https://"),
        samesite="lax",
    )
    return resp


@router.get("/connect/{target}/callback")
def connect_callback(
    target: PublishTarget,
    request: Request,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    # The owner declined on the provider's consent screen, or the provider
    # bounced the request; nothing to store.
    if error or not code or not state:
        return _back_to_frontend(connect_error=target.value)
    try:
        grant = oauth.exchange_code(target, code, state, request.cookies.get(_NONCE_COOKIE))
    except (oauth.OAuthError, httpx.HTTPError) as exc:
        logger.warning("%s connect failed: %s", target.value, exc)
        return _back_to_frontend(connect_error=target.value)
    save_grant(db, target, grant)
    return _back_to_frontend(connected=target.value)


@router.delete("/connections/{target}", status_code=204)
def disconnect(target: PublishTarget, db: Session = Depends(get_db)) -> None:
    delete_connection(db, target)
