"""Clerk JWT verification.

Clerk session tokens are RS256 JWTs signed with keys published at
{issuer}/.well-known/jwks.json. When CLERK_ISSUER is unset (local dev
without auth), every request is treated as anonymous.
"""

from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User


@lru_cache
def _jwks_client() -> jwt.PyJWKClient | None:
    issuer = get_settings().clerk_issuer
    if not issuer:
        return None
    return jwt.PyJWKClient(f"{issuer.rstrip('/')}/.well-known/jwks.json")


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
            issuer=settings.clerk_issuer.rstrip("/"),
            options={"verify_aud": False},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc

    if settings.clerk_authorized_parties:
        allowed = {p.strip() for p in settings.clerk_authorized_parties.split(",")}
        if claims.get("azp") and claims["azp"] not in allowed:
            raise HTTPException(status_code=401, detail="Invalid token origin")
    return claims


def _get_or_create_user(db: Session, claims: dict) -> User:
    clerk_id = claims["sub"]
    user = db.scalar(select(User).where(User.clerk_user_id == clerk_id))
    if user is None:
        user = User(clerk_user_id=clerk_id, email=claims.get("email"))
        db.add(user)
        db.commit()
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
