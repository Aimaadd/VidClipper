"""GET /api/connections: Better Auth-linked targets + first-party Instagram row."""

import pytest

import app.routes.publish as publish_routes
from app.auth import get_current_user_optional
from app.connections import LinkedAccount
from app.main import app
from app.models import PlatformConnection, User

CONNECTIONS_URL = "/api/connections"


@pytest.fixture()
def user(db_session):
    user = User(auth_user_id="user_conn_1", email="conn@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


def account(provider: str, scope: str = "") -> LinkedAccount:
    return LinkedAccount(provider=provider, account_id=f"{provider}-123", scope=scope)


def fake_accounts(monkeypatch, accounts: list[LinkedAccount]) -> None:
    monkeypatch.setattr(
        publish_routes, "get_linked_accounts", lambda db, auth_user_id: accounts
    )


def by_target(resp) -> dict[str, dict]:
    return {c["target"]: c for c in resp.json()}


class TestAuth:
    def test_anonymous_is_401(self, client):
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 401


class TestLinkedTargets:
    def test_google_account_maps_to_youtube_target(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(
            monkeypatch,
            [account("google", "email profile https://www.googleapis.com/auth/youtube.upload")],
        )
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["youtube"]["connected"] is True
        assert conns["youtube"]["can_publish"] is True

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
            [account("tiktok", "user.info.basic video.publish")],
        )
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["tiktok"]["connected"] is True
        assert conns["tiktok"]["can_publish"] is True

    def test_twitter_provider_maps_to_x_target(self, client, user, as_user, monkeypatch):
        fake_accounts(monkeypatch, [account("twitter", "users.read tweet.write")])
        as_user(user)
        conns = by_target(client.get(CONNECTIONS_URL))
        assert conns["x"]["connected"] is True
        assert conns["x"]["can_publish"] is True

    def test_twitter_without_tweet_write_is_connected_but_cannot_publish(
        self, client, user, as_user, monkeypatch
    ):
        fake_accounts(monkeypatch, [account("twitter", "users.read tweet.read")])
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
        other = User(auth_user_id="user_conn_2")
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


class TestDegradedMode:
    def test_missing_better_auth_tables_degrade_to_disconnected(
        self, client, db_session, user, as_user, monkeypatch
    ):
        """get_linked_accounts reports no accounts (e.g. the Better Auth
        `account` table doesn't exist yet); native targets show disconnected
        while the first-party Instagram row keeps working."""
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
        resp = client.get(CONNECTIONS_URL)
        assert resp.status_code == 200
        conns = by_target(resp)
        for target in ("youtube", "tiktok", "x"):
            assert conns[target]["connected"] is False
            assert conns[target]["can_publish"] is False
        assert conns["instagram"]["connected"] is True
        assert conns["instagram"]["username"] == "graminsta"
