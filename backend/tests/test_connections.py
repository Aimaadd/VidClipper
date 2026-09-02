"""GET /api/connections: Clerk-backed targets + first-party Instagram row."""

import pytest

import app.routes.publish as publish_routes
from app.auth import get_current_user_optional
from app.clerk_api import ClerkError, ClerkNotConfiguredError, ExternalAccount
from app.main import app
from app.models import PlatformConnection, User

CONNECTIONS_URL = "/api/connections"


@pytest.fixture()
def user(db_session):
    user = User(clerk_user_id="user_conn_1", email="conn@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


def account(provider: str, scopes: str = "", username: str | None = None) -> ExternalAccount:
    return ExternalAccount(
        provider=provider,
        provider_user_id=f"{provider}-123",
        username=username,
        email=None,
        approved_scopes=scopes,
    )


def fake_accounts(monkeypatch, accounts: list[ExternalAccount]) -> None:
    monkeypatch.setattr(
        publish_routes, "get_external_accounts", lambda clerk_user_id: accounts
    )


def by_target(resp) -> dict[str, dict]:
    return {c["target"]: c for c in resp.json()}


class TestAuth:
    def test_anonymous_is_401(self, client):
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 401


class TestClerkTargets:
    def test_google_account_maps_to_youtube_target(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(
            monkeypatch,
            [account("google", "email profile https://www.googleapis.com/auth/youtube.upload", "creator")],
        )
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["youtube"]["connected"] is True
        assert conns["youtube"]["can_publish"] is True
        assert conns["youtube"]["username"] == "creator"

    def test_google_without_upload_scope_cannot_publish(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [account("google", "email profile")])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["youtube"]["connected"] is True
        assert conns["youtube"]["can_publish"] is False

    def test_tiktok_requires_video_publish_scope(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(
            monkeypatch,
            [account("tiktok", "user.info.basic video.publish", "tokker")],
        )
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["tiktok"]["connected"] is True
        assert conns["tiktok"]["can_publish"] is True

    def test_x_requires_tweet_write_scope(self, client, user, as_user, monkeypatch):
        fake_accounts(monkeypatch, [account("x", "users.read tweet.write")])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["x"]["connected"] is True
        assert conns["x"]["can_publish"] is True

    def test_x_without_tweet_write_is_connected_but_cannot_publish(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [account("x", "users.read tweet.read")])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["x"]["connected"] is True
        assert conns["x"]["can_publish"] is False

    def test_absent_providers_are_disconnected(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [])
        as_user(user)
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 200
        conns = by_target(resp)
        assert set(conns) == {"youtube", "tiktok", "x", "instagram"}
        for target in ("youtube", "tiktok", "x"):
            assert conns[target]["connected"] is False
            assert conns[target]["can_publish"] is False


class TestInstagram:
    def test_instagram_reflects_platform_connection_row(
        self, client, db_session, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [])
        db_session.add(
            PlatformConnection(
                user_id=user.id,
                platform="instagram",
                access_token="ig-token",
                external_username="graminsta",
            )
        )
        db_session.commit()
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["instagram"]["connected"] is True
        assert conns["instagram"]["can_publish"] is True
        assert conns["instagram"]["username"] == "graminsta"

    def test_instagram_disconnected_without_row(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["instagram"]["connected"] is False
        assert conns["instagram"]["can_publish"] is False
        assert conns["instagram"]["username"] is None

    def test_another_users_instagram_row_does_not_leak(
        self, client, db_session, user, as_user, monkeypatch
    ):
        other = User(clerk_user_id="user_conn_2")
        db_session.add(other)
        db_session.commit()
        db_session.add(
            PlatformConnection(
                user_id=other.id, platform="instagram", access_token="t"
            )
        )
        db_session.commit()
        fake_accounts(monkeypatch, [])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["instagram"]["connected"] is False


class TestClerkDegradedMode:
    def test_not_configured_degrades_to_disconnected(
        self, client, db_session, user, as_user, monkeypatch
    ):
        def boom(clerk_user_id):
            raise ClerkNotConfiguredError("CLERK_SECRET_KEY is not set")

        monkeypatch.setattr(publish_routes, "get_external_accounts", boom)
        db_session.add(
            PlatformConnection(
                user_id=user.id,
                platform="instagram",
                access_token="ig-token",
                external_username="graminsta",
            )
        )
        db_session.commit()
        as_user(user)
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 200
        conns = by_target(resp)
        for target in ("youtube", "tiktok", "x"):
            assert conns[target]["connected"] is False
            assert conns[target]["can_publish"] is False
        # Instagram is first-party and must keep working without Clerk.
        assert conns["instagram"]["connected"] is True
        assert conns["instagram"]["username"] == "graminsta"

    def test_clerk_api_error_also_degrades(self, client, user, as_user, monkeypatch):
        def boom(clerk_user_id):
            raise ClerkError("Clerk get user failed: 500")

        monkeypatch.setattr(publish_routes, "get_external_accounts", boom)
        as_user(user)
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 200
        assert all(not c["connected"] for c in resp.json() if c["target"] != "instagram")
