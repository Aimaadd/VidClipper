"""Owner connect flow: signed state, PKCE, connect/callback/disconnect routes,
and token refresh from platform_connections."""

import base64
import hashlib
import time
import urllib.parse
from datetime import timedelta

import httpx
import pytest

from app import oauth
from app.config import get_settings
from app.connections import (
    ConnectionsError,
    OAuthTokenUnavailableError,
    get_access_token,
)
from app.models import PlatformConnection, PublishTarget, utcnow

KEY = b"test-signing-key"


@pytest.fixture()
def configured(monkeypatch):
    s = get_settings()
    for name, value in {
        "google_client_id": "g-id",
        "google_client_secret": "g-secret",
        "tiktok_client_key": "tt-key",
        "tiktok_client_secret": "tt-secret",
        "x_client_id": "x-id",
        "x_client_secret": "x-secret",
        "instagram_app_id": "ig-id",
        "instagram_app_secret": "ig-secret",
        "state_signing_secret": KEY.decode(),
        "api_public_url": "https://api.example.com",
        "frontend_base_url": "https://app.example.com",
    }.items():
        monkeypatch.setattr(s, name, value)
    return s


def install(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(oauth, "_client", lambda: httpx.Client(transport=transport))


def query(url: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


def callback(client, target: str, state: str, browser_nonce: str | None, code: str = "c"):
    """Hit the callback as the browser that started the flow would."""
    client.cookies.clear()
    if browser_nonce is not None:
        client.cookies.set("vc_oauth_nonce", browser_nonce, path="/api/connect")
    return client.get(
        f"/api/connect/{target}/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )


class TestSignedState:
    def test_roundtrip_returns_nonce(self):
        state, nonce = oauth.make_state(PublishTarget.x, KEY)
        assert oauth.verify_state(state, KEY, PublishTarget.x) == nonce

    def test_tampered_payload_is_rejected(self):
        state, _ = oauth.make_state(PublishTarget.x, KEY)
        _, sig = state.split(".")
        forged = base64.urlsafe_b64encode(b'{"t":"x","exp":9999999999,"nonce":"n"}').rstrip(b"=").decode()
        with pytest.raises(oauth.OAuthError):
            oauth.verify_state(f"{forged}.{sig}", KEY, PublishTarget.x)

    def test_wrong_key_is_rejected(self):
        state, _ = oauth.make_state(PublishTarget.x, KEY)
        with pytest.raises(oauth.OAuthError):
            oauth.verify_state(state, b"other-key", PublishTarget.x)

    def test_state_for_another_target_is_rejected(self):
        state, _ = oauth.make_state(PublishTarget.youtube, KEY)
        with pytest.raises(oauth.OAuthError):
            oauth.verify_state(state, KEY, PublishTarget.x)

    def test_expired_state_is_rejected(self, monkeypatch):
        state, _ = oauth.make_state(PublishTarget.x, KEY, ttl_seconds=1)
        later = time.time() + 5
        monkeypatch.setattr(oauth.time, "time", lambda: later)
        with pytest.raises(oauth.OAuthError, match="expired"):
            oauth.verify_state(state, KEY, PublishTarget.x)

    @pytest.mark.parametrize("garbage", ["", "nodot", ".", "a.b", "!!!.???"])
    def test_garbage_is_rejected(self, garbage):
        with pytest.raises(oauth.OAuthError):
            oauth.verify_state(garbage, KEY, PublishTarget.x)


class TestAuthorizationUrl:
    def test_youtube_requests_upload_scope_and_offline_access(self, configured):
        q = query(oauth.authorization_url(PublishTarget.youtube)[0])
        assert q["client_id"] == "g-id"
        assert q["redirect_uri"] == "https://api.example.com/api/connect/youtube/callback"
        assert "youtube.upload" in q["scope"]
        assert q["access_type"] == "offline"
        assert "code_challenge" not in q

    def test_tiktok_uses_client_key(self, configured):
        q = query(oauth.authorization_url(PublishTarget.tiktok)[0])
        assert q["client_key"] == "tt-key"
        assert "client_id" not in q
        assert q["scope"] == "user.info.basic,video.publish"

    def test_x_challenge_matches_the_derived_verifier(self, configured):
        url, nonce = oauth.authorization_url(PublishTarget.x)
        q = query(url)
        assert q["code_challenge_method"] == "S256"
        assert oauth.verify_state(q["state"], KEY, PublishTarget.x) == nonce
        verifier = oauth.pkce_verifier(KEY, nonce)
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        assert q["code_challenge"] == expected
        # The verifier itself must never travel through the browser.
        assert verifier not in url

    def test_unconfigured_target_raises(self, configured, monkeypatch):
        monkeypatch.setattr(configured, "x_client_secret", None)
        with pytest.raises(oauth.OAuthNotConfiguredError):
            oauth.authorization_url(PublishTarget.x)


class TestRoutes:
    def test_connections_list_reports_every_target(self, client, configured, db_session):
        db_session.add(
            PlatformConnection(
                platform="youtube",
                access_token="tok",
                scope="https://www.googleapis.com/auth/youtube.upload",
            )
        )
        db_session.add(
            PlatformConnection(platform="tiktok", access_token="tok", scope="user.info.basic")
        )
        db_session.commit()
        rows = {c["target"]: c for c in client.get("/api/connections").json()}
        assert set(rows) == {"youtube", "tiktok", "x", "instagram"}
        assert rows["youtube"] == {
            "target": "youtube",
            "configured": True,
            "redirect_uri": "https://api.example.com/api/connect/youtube/callback",
            "connected": True,
            "can_publish": True,
            "username": None,
        }
        # Connected without the publish scope: needs a reconnect.
        assert rows["tiktok"]["connected"] and not rows["tiktok"]["can_publish"]
        assert not rows["x"]["connected"]

    def test_unconfigured_target_is_flagged(self, client, configured, monkeypatch):
        monkeypatch.setattr(configured, "tiktok_client_key", None)
        rows = {c["target"]: c for c in client.get("/api/connections").json()}
        assert rows["tiktok"]["configured"] is False

    def test_connect_redirects_and_binds_the_browser(self, client, configured):
        resp = client.get("/api/connect/youtube", follow_redirects=False)
        assert resp.status_code in (302, 307)
        assert resp.headers["location"].startswith("https://accounts.google.com/")
        state = query(resp.headers["location"])["state"]
        nonce = oauth.verify_state(state, KEY, PublishTarget.youtube)
        cookie = resp.headers["set-cookie"]
        assert f"vc_oauth_nonce={nonce}" in cookie
        assert "HttpOnly" in cookie and "Path=/api/connect" in cookie

    def test_connect_unconfigured_is_503(self, client, configured, monkeypatch):
        monkeypatch.setattr(configured, "google_client_id", None)
        assert client.get("/api/connect/youtube", follow_redirects=False).status_code == 503

    def test_unknown_target_is_422(self, client):
        assert client.get("/api/connect/myspace", follow_redirects=False).status_code == 422

    def test_callback_saves_the_grant(self, client, configured, db_session, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/2/oauth2/token":
                form = dict(urllib.parse.parse_qsl(request.content.decode()))
                nonce = oauth.verify_state(state, KEY, PublishTarget.x)
                assert form["code_verifier"] == oauth.pkce_verifier(KEY, nonce)
                assert form["code"] == "the-code"
                return httpx.Response(
                    200,
                    json={
                        "access_token": "at",
                        "refresh_token": "rt",
                        "expires_in": 7200,
                        "scope": "tweet.read tweet.write users.read media.write offline.access",
                    },
                )
            if request.url.path == "/2/users/me":
                return httpx.Response(200, json={"data": {"id": "42", "username": "owner"}})
            return httpx.Response(404)

        install(monkeypatch, handler)
        state, nonce = oauth.make_state(PublishTarget.x, KEY)
        resp = callback(client, "x", state, nonce, code="the-code")
        assert resp.headers["location"] == "https://app.example.com/accounts?connected=x"
        row = db_session.query(PlatformConnection).filter_by(platform="x").one()
        assert (row.access_token, row.refresh_token, row.external_username) == ("at", "rt", "owner")
        assert row.token_expires_at is not None

    def test_reconnect_replaces_the_row(self, client, configured, db_session, monkeypatch):
        db_session.add(PlatformConnection(platform="youtube", access_token="old"))
        db_session.commit()
        install(
            monkeypatch,
            lambda r: httpx.Response(200, json={"access_token": "new", "expires_in": 3600}),
        )
        state, nonce = oauth.make_state(PublishTarget.youtube, KEY)
        callback(client, "youtube", state, nonce)
        rows = db_session.query(PlatformConnection).filter_by(platform="youtube").all()
        assert [r.access_token for r in rows] == ["new"]

    def test_provider_error_redirects_without_storing(self, client, configured, db_session):
        resp = client.get(
            "/api/connect/youtube/callback",
            params={"error": "access_denied"},
            follow_redirects=False,
        )
        assert resp.headers["location"].endswith("/accounts?connect_error=youtube")
        assert db_session.query(PlatformConnection).count() == 0

    def test_forged_state_redirects_without_storing(self, client, configured, db_session):
        state, nonce = oauth.make_state(PublishTarget.youtube, b"attacker-key")
        resp = callback(client, "youtube", state, nonce)
        assert resp.headers["location"].endswith("/accounts?connect_error=youtube")
        assert db_session.query(PlatformConnection).count() == 0

    def test_rejected_code_redirects_without_storing(
        self, client, configured, db_session, monkeypatch
    ):
        install(monkeypatch, lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
        state, nonce = oauth.make_state(PublishTarget.tiktok, KEY)
        resp = callback(client, "tiktok", state, nonce)
        assert resp.headers["location"].endswith("/accounts?connect_error=tiktok")
        assert db_session.query(PlatformConnection).count() == 0

    @pytest.mark.parametrize("browser_nonce", [None, "some-other-nonce"])
    def test_state_from_another_browser_is_rejected(
        self, client, configured, db_session, monkeypatch, browser_nonce
    ):
        install(monkeypatch, lambda r: httpx.Response(200, json={"access_token": "t"}))
        state, _ = oauth.make_state(PublishTarget.youtube, KEY)
        resp = callback(client, "youtube", state, browser_nonce)
        assert resp.headers["location"].endswith("/accounts?connect_error=youtube")
        assert db_session.query(PlatformConnection).count() == 0

    def test_unreadable_provider_response_redirects_with_error(
        self, client, configured, db_session, monkeypatch
    ):
        install(monkeypatch, lambda r: httpx.Response(200, text="<html>oops</html>"))
        state, nonce = oauth.make_state(PublishTarget.youtube, KEY)
        resp = callback(client, "youtube", state, nonce)
        assert resp.headers["location"].endswith("/accounts?connect_error=youtube")
        assert db_session.query(PlatformConnection).count() == 0

    def test_disconnect_is_idempotent(self, client, db_session):
        db_session.add(PlatformConnection(platform="instagram", access_token="tok"))
        db_session.commit()
        assert client.delete("/api/connections/instagram").status_code == 204
        assert client.delete("/api/connections/instagram").status_code == 204
        assert db_session.query(PlatformConnection).count() == 0


class TestInstagram:
    def _handler(self, *, long_status=200, permissions="instagram_business_basic,instagram_business_content_publish"):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/oauth/access_token":
                return httpx.Response(
                    200,
                    json={"data": [{"access_token": "short", "user_id": "17", "permissions": permissions}]},
                )
            if request.url.path == "/access_token":
                if long_status != 200:
                    return httpx.Response(long_status, json={"error": "nope"})
                return httpx.Response(200, json={"access_token": "long", "expires_in": 5184000})
            if request.url.path == "/me":
                return httpx.Response(200, json={"username": "creator"})
            return httpx.Response(404)

        return handler

    def test_stores_the_long_lived_token(self, client, configured, db_session, monkeypatch):
        install(monkeypatch, self._handler())
        state, nonce = oauth.make_state(PublishTarget.instagram, KEY)
        callback(client, "instagram", state, nonce)
        row = db_session.query(PlatformConnection).filter_by(platform="instagram").one()
        assert (row.access_token, row.external_account_id, row.external_username) == (
            "long",
            "17",
            "creator",
        )
        assert row.token_expires_at is not None
        assert oauth.can_publish_with(PublishTarget.instagram, row.scope)

    def test_failed_long_lived_exchange_does_not_store_the_short_token(
        self, client, configured, db_session, monkeypatch
    ):
        install(monkeypatch, self._handler(long_status=400))
        state, nonce = oauth.make_state(PublishTarget.instagram, KEY)
        resp = callback(client, "instagram", state, nonce)
        assert resp.headers["location"].endswith("/accounts?connect_error=instagram")
        assert db_session.query(PlatformConnection).count() == 0

    def test_declined_publish_permission_cannot_publish(
        self, client, configured, db_session, monkeypatch
    ):
        install(monkeypatch, self._handler(permissions="instagram_business_basic"))
        state, nonce = oauth.make_state(PublishTarget.instagram, KEY)
        callback(client, "instagram", state, nonce)
        row = db_session.query(PlatformConnection).filter_by(platform="instagram").one()
        assert not oauth.can_publish_with(PublishTarget.instagram, row.scope)


class TestGetAccessToken:
    def _row(self, db_session, **kw):
        row = PlatformConnection(platform="youtube", access_token="current", **kw)
        db_session.add(row)
        db_session.commit()
        return row

    def test_missing_connection_is_unavailable(self, db_session):
        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(db_session, PublishTarget.youtube)

    def test_unexpired_token_is_returned_as_is(self, db_session):
        self._row(db_session, token_expires_at=utcnow() + timedelta(hours=1))
        assert get_access_token(db_session, PublishTarget.youtube) == ("current", None)

    def test_non_expiring_token_is_returned(self, db_session):
        self._row(db_session)
        assert get_access_token(db_session, PublishTarget.youtube)[0] == "current"

    def test_expired_token_is_refreshed_and_persisted(self, db_session, configured, monkeypatch):
        row = self._row(
            db_session, refresh_token="rt", token_expires_at=utcnow() - timedelta(minutes=1)
        )
        install(
            monkeypatch,
            lambda r: httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600}),
        )
        assert get_access_token(db_session, PublishTarget.youtube)[0] == "fresh"
        db_session.refresh(row)
        assert row.access_token == "fresh"
        assert row.refresh_token == "rt"  # kept when the provider doesn't rotate it

    def test_expired_without_refresh_token_is_unavailable(self, db_session):
        self._row(db_session, token_expires_at=utcnow() - timedelta(minutes=1))
        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(db_session, PublishTarget.youtube)

    def test_rejected_refresh_is_unavailable(self, db_session, configured, monkeypatch):
        self._row(db_session, refresh_token="rt", token_expires_at=utcnow() - timedelta(minutes=1))
        install(monkeypatch, lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
        with pytest.raises(OAuthTokenUnavailableError):
            get_access_token(db_session, PublishTarget.youtube)

    def test_transport_failure_is_retryable(self, db_session, configured, monkeypatch):
        self._row(db_session, refresh_token="rt", token_expires_at=utcnow() - timedelta(minutes=1))

        def boom(request):
            raise httpx.ConnectError("down")

        install(monkeypatch, boom)
        with pytest.raises(ConnectionsError) as excinfo:
            get_access_token(db_session, PublishTarget.youtube)
        assert not isinstance(excinfo.value, OAuthTokenUnavailableError)
