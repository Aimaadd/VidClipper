"""Better Auth session verification.

Better Auth (running in the Next.js app) issues RS256 session JWTs and
publishes its signing keys at {better_auth_url}/api/auth/jwks. The token
subject (`sub`) is the Better Auth user id, which we store on our own
`users` row as `auth_user_id`. When better_auth_url is unset (local dev
without the auth server), requests without a token are anonymous and any
presented token is rejected.
"""

from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User


@lru_cache
def _jwks_client() -> jwt.PyJWKClient | None:
    jwks_url = get_settings().jwks_url()
    if not jwks_url:
        return None
    return jwt.PyJWKClient(jwks_url)


def _verify_token(token: str) -> dict:
    settings = get_settings()
    client = _jwks_client()
    if client is None:
        raise HTTPException(status_code=401, detail="Auth is not configured")
    try:
        signing_key = client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=settings.better_auth_url.rstrip("/") if settings.better_auth_url else None,
            options={"verify_aud": False, "verify_iss": bool(settings.better_auth_url)},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc

    if not claims.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid token")
    return claims


def _get_or_create_user(db: Session, claims: dict) -> User:
    auth_id = claims["sub"]
    user = db.scalar(select(User).where(User.auth_user_id == auth_id))
    if user is not None:
        return user

    # Concurrent first requests race on the unique auth_user_id constraint;
    # the loser rolls back and adopts the winner's row (works on SQLite and
    # Postgres alike, unlike dialect-specific ON CONFLICT).
    user = User(auth_user_id=auth_id, email=claims.get("email"))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        user = db.scalar(select(User).where(User.auth_user_id == auth_id))
        if user is None:
            raise
    return user


def get_current_user_optional(
    request: Request, db: Session = Depends(get_db)
) -> User | None:
    """Anonymous access allowed: returns None without an Authorization header."""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        return None
    claims = _verify_token(auth_header[7:])
    return _get_or_create_user(db, claims)


def get_current_user(user: User | None = Depends(get_current_user_optional)) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user
