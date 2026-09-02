"""Better Auth session verification: real RS256 signature checks, claim
validation, user provisioning (including the first-request race), and the
loud startup warning when auth is disabled."""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app import auth
from app import main as app_main
from app.config import Settings
from app.models import User

ISSUER = "https://auth.vidclipper.test"


def make_settings(**kwargs) -> Settings:
    # _env_file=None shields tests from a developer's real backend/.env.
    return Settings(_env_file=None, **kwargs)


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(private_key, claims: dict | None = None, **overrides) -> str:
    """Sign a Better Auth-style session JWT with the test RSA key."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "user_1",
        "iss": ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    if claims is not None:
        payload = dict(claims)
    payload.update(overrides)
    return jwt.encode(payload, private_key, algorithm="RS256")


@pytest.fixture()
def auth_env(monkeypatch, rsa_key):
    """Configure auth with better_auth_url set and a JWKS client that hands
    back the test key, so jwt.decode performs real RS256 verification."""
    settings = make_settings(better_auth_url=ISSUER)
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    fake_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda token: SimpleNamespace(
            key=rsa_key.public_key()
        )
    )
    # _jwks_client is lru_cached on the real settings; replace the name and
    # clear the real cache so no stale client leaks between tests. (Keep a
    # reference: at teardown the module attribute is still the patched lambda.)
    real_jwks_client = auth._jwks_client
    real_jwks_client.cache_clear()
    monkeypatch.setattr(auth, "_jwks_client", lambda: fake_client)
    yield settings
    real_jwks_client.cache_clear()


class TestVerifyToken:
    def test_valid_token_returns_claims(self, auth_env, rsa_key):
        claims = auth._verify_token(make_token(rsa_key, sub="user_ok"))
        assert claims["sub"] == "user_ok"
        assert claims["iss"] == ISSUER

    def test_expired_token_is_401(self, auth_env, rsa_key):
        past = datetime.now(timezone.utc) - timedelta(minutes=10)
        token = make_token(rsa_key, exp=past)
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token(token)
        assert exc_info.value.status_code == 401

    def test_garbage_token_is_401(self, auth_env):
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token("not.a.jwt")
        assert exc_info.value.status_code == 401

    def test_token_signed_with_other_key_is_401(self, auth_env):
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token(make_token(other_key))
        assert exc_info.value.status_code == 401

    def test_wrong_issuer_is_401(self, auth_env, rsa_key):
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token(make_token(rsa_key, iss="https://evil.example.com"))
        assert exc_info.value.status_code == 401

    def test_missing_sub_is_401_not_500(self, auth_env, rsa_key):
        now = datetime.now(timezone.utc)
        token = make_token(
            rsa_key, claims={"iss": ISSUER, "iat": now, "exp": now + timedelta(minutes=5)}
        )
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token(token)
        assert exc_info.value.status_code == 401

    def test_empty_sub_is_401(self, auth_env, rsa_key):
        with pytest.raises(HTTPException) as exc_info:
            auth._verify_token(make_token(rsa_key, sub=""))
        assert exc_info.value.status_code == 401


class TestNotConfigured:
    def test_token_rejected_when_jwks_url_unset(self, monkeypatch, rsa_key):
        """No better_auth_url -> the real _jwks_client returns None and any
        presented token is a 401 'Auth is not configured'."""
        monkeypatch.setattr(auth, "get_settings", lambda: make_settings())
        auth._jwks_client.cache_clear()
        try:
            with pytest.raises(HTTPException) as exc_info:
                auth._verify_token(make_token(rsa_key))
        finally:
            auth._jwks_client.cache_clear()
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Auth is not configured"


class TestUserProvisioning:
    def test_valid_token_auto_creates_user(self, db_session, auth_env, rsa_key):
        """Full dependency path: Bearer header -> verified claims -> a users
        row keyed by auth_user_id = token sub."""
        token = make_token(rsa_key, sub="user_new", email="new@example.com")
        request = Request(
            {
                "type": "http",
                "headers": [(b"authorization", f"Bearer {token}".encode())],
            }
        )
        user = auth.get_current_user_optional(request, db_session)
        assert user is not None
        assert user.auth_user_id == "user_new"
        assert user.email == "new@example.com"
        row = db_session.scalar(select(User).where(User.auth_user_id == "user_new"))
        assert row is not None and row.id == user.id

    def test_returns_existing_user(self, db_session):
        existing = User(auth_user_id="user_existing")
        db_session.add(existing)
        db_session.commit()

        user = auth._get_or_create_user(db_session, {"sub": "user_existing"})
        assert user.id == existing.id

    def test_concurrent_first_requests_do_not_500(self, session_factory, monkeypatch):
        """Simulate the race: the loser's SELECT runs before the winner commits,
        its INSERT then hits the unique constraint (IntegrityError), and it must
        recover by adopting the winner's row instead of raising."""
        winner_session = session_factory()
        winner = User(auth_user_id="user_race", email="winner@example.com")
        winner_session.add(winner)
        winner_session.commit()

        loser_session = session_factory()
        real_scalar = loser_session.scalar
        calls = {"count": 0}

        def racing_scalar(stmt):
            calls["count"] += 1
            if calls["count"] == 1:
                return None  # pre-commit view: the winner's row is not visible yet
            return real_scalar(stmt)

        monkeypatch.setattr(loser_session, "scalar", racing_scalar)

        user = auth._get_or_create_user(loser_session, {"sub": "user_race"})
        assert user.auth_user_id == "user_race"
        assert user.id == winner.id
        assert calls["count"] == 2  # initial miss + post-conflict re-select

        winner_session.close()
        loser_session.close()


class TestStartupWarning:
    def test_warns_when_better_auth_url_unset(self, caplog, monkeypatch):
        monkeypatch.setattr(app_main, "get_settings", lambda: make_settings())
        with caplog.at_level(logging.WARNING, logger="app.main"):
            with TestClient(app_main.app):
                pass
        assert any("Auth disabled" in record.message for record in caplog.records)

    def test_silent_when_better_auth_url_set(self, caplog, monkeypatch):
        monkeypatch.setattr(
            app_main, "get_settings", lambda: make_settings(better_auth_url=ISSUER)
        )
        with caplog.at_level(logging.WARNING, logger="app.main"):
            with TestClient(app_main.app):
                pass
        assert not any("Auth disabled" in record.message for record in caplog.records)
