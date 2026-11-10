"""Publish-target tokens (platform_connections).

One row per PublishTarget. The connect flow saves grants here; the publish
worker reads a fresh access token, refreshing and persisting it when the
stored one has expired.
"""

import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import oauth
from app.models import PlatformConnection, PublishTarget

logger = logging.getLogger(__name__)

# Refresh a little before actual expiry.
_EXPIRY_SKEW = timedelta(seconds=60)


class ConnectionsError(RuntimeError):
    """Transient failure obtaining a token (network/provider); retryable."""


class OAuthTokenUnavailableError(ConnectionsError):
    """No usable token for the target — the owner must (re)connect it."""


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _expiry(grant: oauth.TokenGrant) -> datetime | None:
    if not grant.expires_in:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=grant.expires_in)


def _is_expired(conn: PlatformConnection) -> bool:
    expires_at = _as_utc(conn.token_expires_at)
    return expires_at is not None and expires_at - _EXPIRY_SKEW <= datetime.now(timezone.utc)


def get_connection(db: Session, target: PublishTarget) -> PlatformConnection | None:
    return db.scalar(select(PlatformConnection).where(PlatformConnection.platform == target.value))


def save_grant(db: Session, target: PublishTarget, grant: oauth.TokenGrant) -> PlatformConnection:
    conn = get_connection(db, target)
    if conn is None:
        conn = PlatformConnection(platform=target.value)
        db.add(conn)
    conn.access_token = grant.access_token
    conn.refresh_token = grant.refresh_token
    conn.token_expires_at = _expiry(grant)
    conn.scope = grant.scope
    conn.external_account_id = grant.account_id
    conn.external_username = grant.username
    db.commit()
    return conn


def delete_connection(db: Session, target: PublishTarget) -> None:
    conn = get_connection(db, target)
    if conn is not None:
        db.delete(conn)
        db.commit()


def get_access_token(db: Session, target: PublishTarget) -> tuple[str, str | None]:
    """Return (access_token, external_account_id) for the target.

    Raises OAuthTokenUnavailableError when there is no connection or the
    token cannot be renewed (reconnect required), ConnectionsError on
    transient refresh failures.
    """
    conn = get_connection(db, target)
    if conn is None:
        raise OAuthTokenUnavailableError(f"No {target.value} connection")
    if not _is_expired(conn):
        return conn.access_token, conn.external_account_id

    # X and TikTok refresh tokens are single-use: concurrent workers must not
    # both redeem one. Lock the row, then re-check — another worker may have
    # refreshed it while we waited. The commit below releases the lock.
    conn = db.scalar(
        select(PlatformConnection)
        .where(PlatformConnection.id == conn.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if conn is None:
        raise OAuthTokenUnavailableError(f"No {target.value} connection")
    if not _is_expired(conn):
        db.commit()
        return conn.access_token, conn.external_account_id
    if not conn.refresh_token:
        db.commit()
        raise OAuthTokenUnavailableError(f"{target.value} token expired")

    try:
        grant = oauth.refresh(target, conn.refresh_token)
    except oauth.OAuthError as exc:
        db.commit()
        raise OAuthTokenUnavailableError(str(exc)) from exc
    except httpx.HTTPError as exc:
        db.commit()
        raise ConnectionsError(f"{target.value} token refresh request failed: {exc}") from exc

    conn.access_token = grant.access_token
    conn.refresh_token = grant.refresh_token
    conn.token_expires_at = _expiry(grant)
    if grant.scope:
        conn.scope = grant.scope
    db.commit()
    return conn.access_token, conn.external_account_id
