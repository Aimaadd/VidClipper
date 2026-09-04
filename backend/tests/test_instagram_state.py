"""Instagram connect signed OAuth state: the callback authenticates the user
from an HMAC-signed state param (cross-site-safe), not from a cookie."""

import urllib.parse

import httpx
import pytest
from sqlalchemy import select

import app.routes.publish as publish
from app.auth import get_current_user_optional
from app.config import get_settings
from app.main import app
from app.models import PlatformConnection, User

CALLBACK = "/api/connect/instagram/callback"


@pytest.fixture()
def owner(db_session):
    user = User(auth_user_id="user_ig_state", email="ig@example.com")
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def as_user():
    def activate(user: User | None):
        app.dependency_overrides[get_current_user_optional] = lambda: user

    yield activate
    app.dependency_overrides.pop(get_current_user_optional, None)


@pytest.fixture()
def ig_config(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "instagram_app_id", "ig-app-id")
    monkeypatch.setattr(settings, "instagram_app_secret", "ig-secret")
    monkeypatch.setattr(
        settings,
        "instagram_redirect_uri",
        "https://api.example.com/api/connect/instagram/callback",
    )
    return settings


@pytest.fixture()
def ig_api(monkeypatch):
    """Mock Instagram's token/graph endpoints via httpx MockTransport."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.instagram.com" and request.url.path == "/oauth/access_token":
            return httpx.Response(200, json={"access_token": "short-tok", "user_id": 111})
        if request.url.host == "graph.instagram.com" and request.url.path == "/access_token":
            return httpx.Response(
                200, json={"access_token": "long-tok", "expires_in": 5183944}
            )
        if request.url.host == "graph.instagram.com" and request.url.path == "/me":
            return httpx.Response(200, json={"username": "iguser", "user_id": "111"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    real_client = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        publish.httpx, "Client", lambda **kwargs: real_client(transport=transport)
    )


def make_state(user_id: str, *, ttl_seconds: int = 600, key: bytes | None = None) -> str:
    key = key or publish._state_key(get_settings())
    return publish.make_signed_state(user_id, key, ttl_seconds=ttl_seconds)


class TestSignedStateHelpers:
    def test_round_trip(self, ig_config):
        key = publish._state_key(ig_config)
        state = publish.make_signed_state("user-123", key)
        assert publish.verify_signed_state(state, key) == "user-123"

    def test_key_falls_back_to_instagram_app_secret(self, ig_config, monkeypatch):
        monkeypatch.setattr(ig_config, "state_signing_secret", None)
        assert publish._state_key(ig_config) == b"ig-secret"
        monkeypatch.setattr(ig_config, "state_signing_secret", "dedicated-key")
        assert publish._state_key(ig_config) == b"dedicated-key"

    def test_state_signed_with_wrong_key_is_rejected(self, ig_config):
        state = make_state("user-123", key=b"some-other-key")
        with pytest.raises(Exception) as exc_info:
            publish.verify_signed_state(state, publish._state_key(ig_config))
        assert exc_info.value.status_code == 400


class TestConnectRedirect:
    def test_state_in_redirect_is_signed_and_carries_user_id(
        self, client, owner, as_user, ig_config
    ):
        as_user(owner)
        resp = client.get("/api/connect/instagram", follow_redirects=False)
        assert resp.status_code in (302, 307)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(resp.headers["location"]).query)
        state = query["state"][0]
        assert publish.verify_signed_state(state, publish._state_key(ig_config)) == owner.id


class TestCallback:
    def test_valid_state_connects_without_any_cookie(
        self, client, db_session, owner, ig_config, ig_api
    ):
        client.cookies.clear()  # cross-site deploy: the state cookie never arrives
        state = make_state(owner.id)
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
        assert resp.status_code in (302, 307)
        assert resp.headers["location"].endswith("/?connected=instagram")

        conn = db_session.scalar(
            select(PlatformConnection).where(
                PlatformConnection.user_id == owner.id,
                PlatformConnection.platform == "instagram",
            )
        )
        assert conn is not None
        assert conn.access_token == "long-tok"
        assert conn.external_username == "iguser"

    def test_tampered_signature_is_400(self, client, owner, ig_config, ig_api):
        state = make_state(owner.id)
        body, _, sig = state.rpartition(".")
        tampered = f"{body}.{'A' if not sig.startswith('A') else 'B'}{sig[1:]}"
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": tampered},
            follow_redirects=False,
        )
        assert resp.status_code == 400

    def test_payload_swap_with_kept_signature_is_400(
        self, client, owner, ig_config, ig_api
    ):
        # Reusing a valid signature over a different payload must fail.
        victim_state = make_state(owner.id)
        _, _, sig = victim_state.rpartition(".")
        attacker_body, _, _ = make_state("attacker-user").rpartition(".")
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": f"{attacker_body}.{sig}"},
            follow_redirects=False,
        )
        assert resp.status_code == 400

    def test_expired_state_is_400(self, client, owner, ig_config, ig_api):
        state = make_state(owner.id, ttl_seconds=-1)
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert "expired" in resp.json()["detail"].lower()

    def test_garbage_state_is_400(self, client, ig_config, ig_api):
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": "not-a-signed-state"},
            follow_redirects=False,
        )
        assert resp.status_code == 400

    def test_unknown_user_in_valid_state_is_400(self, client, ig_config, ig_api):
        state = make_state("no-such-user")
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
        assert resp.status_code == 400

    def test_mismatched_cookie_when_present_is_400(
        self, client, owner, ig_config, ig_api
    ):
        # Same-site defense in depth: a browser that DID send the cookie must
        # present the matching state.
        state = make_state(owner.id)
        client.cookies.set("ig_oauth_state", make_state(owner.id))
        resp = client.get(
            CALLBACK,
            params={"code": "auth-code", "state": state},
            follow_redirects=False,
        )
        assert resp.status_code == 400
