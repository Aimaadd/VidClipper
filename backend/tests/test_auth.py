"""Auth enforcement (P1-5): azp allowlist, missing sub, provisioning race,
and the loud startup warning when auth is disabled."""

import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import auth
from app import main as app_main
from app.config import Settings
from app.models import User

ISSUER = "https://test.clerk.accounts.dev"


@pytest.fixture()
def verify(monkeypatch):
    """Return a helper that runs _verify_token against fixed decoded claims.

    Signature verification is bypassed (fake JWKS client + fake jwt.decode);
    these tests target the claim checks layered on top of it.
    """

    def run(claims: dict, authorized_parties: str | None = None) -> dict:
        settings = Settings(
            clerk_issuer=ISSUER, clerk_authorized_parties=authorized_parties
        )
        monkeypatch.setattr(auth, "get_settings", lambda: settings)
        fake_client = SimpleNamespace(
            get_signing_key_from_jwt=lambda token: SimpleNamespace(key="fake-key")
        )
        monkeypatch.setattr(auth, "_jwks_client", lambda: fake_client)
        monkeypatch.setattr(auth.jwt, "decode", lambda *args, **kwargs: dict(claims))
        return auth._verify_token("fake.jwt.token")

    return run


class TestAzpEnforcement:
    PARTIES = "https://app.example.com, https://staging.example.com"

    def test_missing_azp_rejected_when_parties_configured(self, verify):
        with pytest.raises(HTTPException) as exc_info:
            verify({"sub": "user_1"}, authorized_parties=self.PARTIES)
        assert exc_info.value.status_code == 401

    def test_mismatched_azp_rejected(self, verify):
        with pytest.raises(HTTPException) as exc_info:
            verify(
                {"sub": "user_1", "azp": "https://evil.example.com"},
                authorized_parties=self.PARTIES,
            )
        assert exc_info.value.status_code == 401

    @pytest.mark.parametrize(
        "azp", ["https://app.example.com", "https://staging.example.com"]
    )
    def test_allowlisted_azp_accepted(self, verify, azp):
        claims = verify({"sub": "user_1", "azp": azp}, authorized_parties=self.PARTIES)
        assert claims["sub"] == "user_1"

    def test_azp_not_required_when_parties_unset(self, verify):
        claims = verify({"sub": "user_1"}, authorized_parties=None)
        assert claims["sub"] == "user_1"


class TestMissingSub:
    def test_missing_sub_is_401_not_500(self, verify):
        with pytest.raises(HTTPException) as exc_info:
            verify({"azp": "https://app.example.com"}, authorized_parties=None)
        assert exc_info.value.status_code == 401

    def test_empty_sub_is_401(self, verify):
        with pytest.raises(HTTPException) as exc_info:
            verify({"sub": ""}, authorized_parties=None)
        assert exc_info.value.status_code == 401


class TestUserProvisioning:
    def test_creates_user_on_first_request(self, db_session):
        user = auth._get_or_create_user(
            db_session, {"sub": "user_new", "email": "new@example.com"}
        )
        assert user.clerk_user_id == "user_new"
        assert user.email == "new@example.com"

    def test_returns_existing_user(self, db_session):
        existing = User(clerk_user_id="user_existing")
        db_session.add(existing)
        db_session.commit()

        user = auth._get_or_create_user(db_session, {"sub": "user_existing"})
        assert user.id == existing.id

    def test_concurrent_first_requests_do_not_500(self, session_factory, monkeypatch):
        """Simulate the race: the loser's SELECT runs before the winner commits,
        its INSERT then hits the unique constraint, and it must recover by
        adopting the winner's row instead of raising."""
        winner_session = session_factory()
        winner = User(clerk_user_id="user_race", email="winner@example.com")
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
        assert user.clerk_user_id == "user_race"
        assert user.id == winner.id
        assert calls["count"] == 2  # initial miss + post-conflict re-select

        winner_session.close()
        loser_session.close()


class TestStartupWarning:
    def test_warns_when_clerk_issuer_unset(self, caplog, monkeypatch):
        monkeypatch.setattr(
            app_main, "get_settings", lambda: Settings(clerk_issuer=None)
        )
        with caplog.at_level(logging.WARNING, logger="app.main"):
            with TestClient(app_main.app):
                pass
        assert any("Auth disabled" in record.message for record in caplog.records)

    def test_silent_when_clerk_issuer_set(self, caplog, monkeypatch):
        monkeypatch.setattr(
            app_main, "get_settings", lambda: Settings(clerk_issuer=ISSUER)
        )
        with caplog.at_level(logging.WARNING, logger="app.main"):
            with TestClient(app_main.app):
                pass
        assert not any("Auth disabled" in record.message for record in caplog.records)
