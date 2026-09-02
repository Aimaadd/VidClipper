"""Clerk Backend API client: external accounts and OAuth token retrieval.

All HTTP is served by httpx.MockTransport; no network is touched.
"""

import httpx
import pytest

import app.clerk_api as clerk_api
from app.clerk_api import (
    ClerkError,
    ClerkNotConfiguredError,
    OAuthTokenUnavailableError,
    get_external_accounts,
    get_oauth_token,
)
from app.config import Settings


def make_settings(**kwargs) -> Settings:
    # _env_file=None shields tests from a developer's real backend/.env.
    return Settings(_env_file=None, **kwargs)


@pytest.fixture()
def clerk(monkeypatch):
    """Route clerk_api's httpx.Client through a MockTransport handler."""

    def install(handler):
        requests: list[httpx.Request] = []

        def recording_handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        transport = httpx.MockTransport(recording_handler)
        real_client = httpx.Client

        def patched_client(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        monkeypatch.setattr(clerk_api.httpx, "Client", patched_client)
        monkeypatch.setattr(
            clerk_api, "get_settings", lambda: make_settings(clerk_secret_key="sk_test_123")
        )
        return requests

    return install


class TestNotConfigured:
    def test_get_external_accounts_without_secret(self, monkeypatch):
        monkeypatch.setattr(clerk_api, "get_settings", lambda: make_settings())
        with pytest.raises(ClerkNotConfiguredError):
            get_external_accounts("user_abc")

    def test_get_oauth_token_without_secret(self, monkeypatch):
        monkeypatch.setattr(clerk_api, "get_settings", lambda: make_settings())
        with pytest.raises(ClerkNotConfiguredError):
            get_oauth_token("user_abc", "google")


class TestGetExternalAccounts:
    def test_provider_normalization_and_fields(self, clerk):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/users/user_abc"
            return httpx.Response(
                200,
                json={
                    "external_accounts": [
                        {
                            "provider": "oauth_google",
                            "provider_user_id": "g-1",
                            "username": None,
                            "first_name": "Ada",
                            "email_address": "ada@example.com",
                            "approved_scopes": "email https://www.googleapis.com/auth/youtube.upload",
                        },
                        {
                            "provider": "oauth_custom_kick",
                            "provider_user_id": "k-1",
                            "username": "adak",
                            "email_address": None,
                            "approved_scopes": None,
                        },
                    ]
                },
            )

        requests = clerk(handler)
        accounts = get_external_accounts("user_abc")

        assert [a.provider for a in accounts] == ["google", "kick"]
        google, kick = accounts
        assert google.provider_user_id == "g-1"
        # username falls back to first_name when Clerk has no username.
        assert google.username == "Ada"
        assert google.email == "ada@example.com"
        assert "youtube.upload" in google.approved_scopes
        assert kick.username == "adak"
        # Null scopes normalize to an empty string, never None.
        assert kick.approved_scopes == ""
        assert len(requests) == 1
        assert requests[0].headers["authorization"] == "Bearer sk_test_123"

    def test_no_external_accounts(self, clerk):
        clerk(lambda request: httpx.Response(200, json={"external_accounts": []}))
        assert get_external_accounts("user_abc") == []

    def test_non_200_raises_clerk_error(self, clerk):
        clerk(lambda request: httpx.Response(500, json={"errors": ["boom"]}))
        with pytest.raises(ClerkError):
            get_external_accounts("user_abc")


class TestGetOAuthToken:
    def test_returns_first_token_and_prefixes_provider(self, clerk):
        def handler(request: httpx.Request) -> httpx.Response:
            assert (
                request.url.path
                == "/v1/users/user_abc/oauth_access_tokens/oauth_google"
            )
            return httpx.Response(
                200,
                json={"data": [{"token": "ya29.fresh", "provider": "oauth_google"}]},
            )

        clerk(handler)
        assert get_oauth_token("user_abc", "google") == "ya29.fresh"

    def test_already_prefixed_provider_not_double_prefixed(self, clerk):
        seen_paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            return httpx.Response(200, json={"data": [{"token": "tok"}]})

        clerk(handler)
        assert get_oauth_token("user_abc", "oauth_tiktok") == "tok"
        assert seen_paths == ["/v1/users/user_abc/oauth_access_tokens/oauth_tiktok"]

    def test_bare_list_payload_supported(self, clerk):
        # Older Clerk API versions return a bare list instead of {"data": [...]}.
        clerk(lambda request: httpx.Response(200, json=[{"token": "tok-legacy"}]))
        assert get_oauth_token("user_abc", "x") == "tok-legacy"

    def test_404_raises_token_unavailable(self, clerk):
        clerk(lambda request: httpx.Response(404, json={"errors": ["not found"]}))
        with pytest.raises(OAuthTokenUnavailableError):
            get_oauth_token("user_abc", "google")

    def test_empty_data_raises_token_unavailable(self, clerk):
        clerk(lambda request: httpx.Response(200, json={"data": []}))
        with pytest.raises(OAuthTokenUnavailableError):
            get_oauth_token("user_abc", "google")

    def test_missing_token_field_raises_token_unavailable(self, clerk):
        clerk(lambda request: httpx.Response(200, json={"data": [{"token": None}]}))
        with pytest.raises(OAuthTokenUnavailableError):
            get_oauth_token("user_abc", "google")
