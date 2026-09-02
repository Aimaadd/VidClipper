"""app.connections: reading and refreshing Better Auth `account` rows.

Runs directly against the SQLite test DB. The Better Auth `account` table is
not part of our SQLAlchemy Base (it belongs to the Next.js app), so it is
created ad hoc with its real quoted camelCase columns. Token refresh HTTP is
faked at app.connections.httpx.post; no network is touched.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

import app.connections as connections
from app.config import Settings
from app.connections import (
    LinkedAccount,
    OAuthTokenUnavailableError,
    get_access_token,
    get_linked_accounts,
)

USER_ID = "ba_user_1"


def make_settings(**kwargs) -> Settings:
    # _env_file=None shields tests from a developer's real backend/.env.
    return Settings(_env_file=None, **kwargs)


@pytest.fixture()
def account_table(db_session):
    """SQLite copy of Better Auth's `account` table (quoted camelCase)."""
    db_session.execute(
        text(
            'CREATE TABLE "account" ("id" TEXT, "userId" TEXT, "providerId" TEXT, '
            '"accountId" TEXT, "accessToken" TEXT, "refreshToken" TEXT, '
            '"accessTokenExpiresAt" TIMESTAMP, "scope" TEXT)'
        )
    )
    db_session.commit()
    return db_session


def insert_account(
    db,
    provider: str,
    *,
    user_id: str = USER_ID,
    account_id: str | None = None,
    access_token: str | None = "tok",
    refresh_token: str | None = None,
    expires_at: datetime | None = None,
    scope: str | None = "",
) -> None:
    db.execute(
        text(
            'INSERT INTO "account" ("id", "userId", "providerId", "accountId", '
            '"accessToken", "refreshToken", "accessTokenExpiresAt", "scope") '
            "VALUES (:id, :uid, :pid, :aid, :at, :rt, :exp, :scope)"
        ),
        {
            "id": f"acct-{provider}-{user_id}",
            "uid": user_id,
            "pid": provider,
            "aid": account_id or f"{provider}-123",
            "at": access_token,
            "rt": refresh_token,
            "exp": expires_at.isoformat() if expires_at else None,
            "scope": scope,
        },
    )
    db.commit()


def read_account_row(db, provider: str, user_id: str = USER_ID):
    return db.execute(
        text(
            'SELECT "accessToken", "refreshToken", "accessTokenExpiresAt" '
            'FROM "account" WHERE "userId" = :uid AND "providerId" = :pid'
        ),
        {"uid": user_id, "pid": provider},
    ).first()


class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


@pytest.fixture()
def fake_post(monkeypatch):
    """Replace app.connections.httpx.post; install(status, payload) -> calls."""

    def install(status_code: int, payload: dict) -> list[dict]:
        calls: list[dict] = []

        def post(url, data=None, headers=None, auth=None, timeout=None):
            calls.append({"url": url, "data": data, "headers": headers, "auth": auth})
            return FakeResponse(status_code, payload)

        monkeypatch.setattr(connections.httpx, "post", post)
        return calls

    return install


class TestGetLinkedAccounts:
    def test_returns_rows_for_the_user(self, account_table):
        insert_account(
            account_table, "google", account_id="g-1", scope="email youtube.upload"
        )
        insert_account(account_table, "tiktok", account_id="tt-1", scope="video.publish")
        insert_account(account_table, "google", user_id="someone_else")

        accounts = get_linked_accounts(account_table, USER_ID)

        assert sorted(a.provider for a in accounts) == ["google", "tiktok"]
        google = next(a for a in accounts if a.provider == "google")
        assert google == LinkedAccount(
            provider="google", account_id="g-1", scope="email youtube.upload"
        )

    def test_null_scope_normalizes_to_empty_string(self, account_table):
        insert_account(account_table, "twitter", scope=None)
        (acct,) = get_linked_accounts(account_table, USER_ID)
        assert acct.scope == ""

    def test_no_rows_is_empty_list(self, account_table):
        assert get_linked_accounts(account_table, USER_ID) == []

    def test_missing_table_degrades_to_empty_list(self, db_session):
        # Fresh test DB without the Better Auth tables (local dev).
        assert get_linked_accounts(db_session, USER_ID) == []


class TestGetAccessToken:
    def test_no_row_raises_token_unavailable(self, account_table):
        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(account_table, USER_ID, "google")

    def test_valid_non_expired_token_returned_as_is(self, account_table, fake_post):
        calls = fake_post(200, {"access_token": "should-not-be-used"})
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        insert_account(
            account_table, "google", access_token="fresh-tok", refresh_token="r1",
            expires_at=future,
        )

        assert get_access_token(account_table, USER_ID, "google") == "fresh-tok"
        assert calls == []  # no refresh HTTP round-trip

    def test_token_without_expiry_returned_as_is(self, account_table, fake_post):
        calls = fake_post(200, {"access_token": "should-not-be-used"})
        insert_account(account_table, "tiktok", access_token="eternal-tok")

        assert get_access_token(account_table, USER_ID, "tiktok") == "eternal-tok"
        assert calls == []

    def test_expired_token_refreshes_and_persists(
        self, account_table, fake_post, monkeypatch
    ):
        monkeypatch.setattr(
            connections,
            "get_settings",
            lambda: make_settings(
                google_client_id="cid", google_client_secret="csec"
            ),
        )
        calls = fake_post(
            200, {"access_token": "new-tok", "expires_in": 3600, "refresh_token": "r2"}
        )
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        insert_account(
            account_table, "google", access_token="stale-tok", refresh_token="r1",
            expires_at=past,
        )

        token = get_access_token(account_table, USER_ID, "google")

        assert token == "new-tok"
        (call,) = calls
        assert call["data"]["grant_type"] == "refresh_token"
        assert call["data"]["refresh_token"] == "r1"
        assert call["data"]["client_id"] == "cid"
        assert call["data"]["client_secret"] == "csec"

        # The refreshed token and rotated refresh token were persisted.
        row = read_account_row(account_table, "google")
        assert row[0] == "new-tok"
        assert row[1] == "r2"
        assert row[2] is not None  # new expiry recorded

    def test_refresh_skew_triggers_early_refresh(self, account_table, fake_post, monkeypatch):
        """A token expiring within the 60s skew window is treated as expired."""
        monkeypatch.setattr(
            connections,
            "get_settings",
            lambda: make_settings(google_client_id="cid", google_client_secret="csec"),
        )
        fake_post(200, {"access_token": "new-tok", "expires_in": 3600})
        soon = datetime.now(timezone.utc) + timedelta(seconds=30)
        insert_account(
            account_table, "google", access_token="nearly-stale", refresh_token="r1",
            expires_at=soon,
        )
        assert get_access_token(account_table, USER_ID, "google") == "new-tok"

    def test_refresh_without_provider_credentials_raises(
        self, account_table, fake_post, monkeypatch
    ):
        monkeypatch.setattr(connections, "get_settings", lambda: make_settings())
        calls = fake_post(200, {"access_token": "unreachable"})
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        insert_account(
            account_table, "google", access_token="stale-tok", refresh_token="r1",
            expires_at=past,
        )

        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(account_table, USER_ID, "google")
        assert calls == []  # never got as far as the HTTP call

    def test_provider_rejection_raises_token_unavailable(
        self, account_table, fake_post, monkeypatch
    ):
        monkeypatch.setattr(
            connections,
            "get_settings",
            lambda: make_settings(google_client_id="cid", google_client_secret="csec"),
        )
        fake_post(400, {"error": "invalid_grant"})
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        insert_account(
            account_table, "google", access_token="stale-tok", refresh_token="r1",
            expires_at=past,
        )

        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(account_table, USER_ID, "google")
