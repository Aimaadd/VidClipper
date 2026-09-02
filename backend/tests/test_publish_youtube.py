"""YouTube publisher tests: resumable init + upload against a MockTransport."""

import json

import httpx
import pytest

from worker.publish import youtube
from worker.publish.base import PublishError, PublishRequest

SESSION_URL = "https://uploads.example/session-abc"


@pytest.fixture()
def req(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4-bytes")
    return PublishRequest(
        clip_local_path=clip,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="My clip",
        caption="the caption",
        privacy="public",
        access_token="yt-token",
    )


def install(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(youtube, "_client", lambda: httpx.Client(transport=transport))


def happy_handler(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url.copy_with(query=None)), request))
        if request.method == "POST":
            return httpx.Response(200, headers={"Location": SESSION_URL})
        return httpx.Response(200, json={"id": "vid123"})

    return handler


def test_happy_path_returns_watch_url_and_calls_in_order(monkeypatch, req):
    calls: list = []
    install(monkeypatch, happy_handler(calls))

    result = youtube.publish(req)

    assert result.external_id == "vid123"
    assert result.external_url == "https://www.youtube.com/watch?v=vid123"
    assert [(m, u) for m, u, _ in calls] == [
        ("POST", youtube.UPLOAD_INIT_URL),
        ("PUT", SESSION_URL),
    ]
    init = calls[0][2]
    assert init.url.params["uploadType"] == "resumable"
    assert init.url.params["part"] == "snippet,status"
    assert init.headers["Authorization"] == "Bearer yt-token"
    body = json.loads(init.content)
    assert body == {
        "snippet": {"title": "My clip", "description": "the caption"},
        "status": {"privacyStatus": "public"},
    }
    upload = calls[1][2]
    assert upload.content == b"mp4-bytes"
    assert upload.headers["Content-Type"] == "video/mp4"


@pytest.mark.parametrize(
    "privacy,expected", [("public", "public"), ("private", "private"), ("weird", "private")]
)
def test_privacy_mapping_defaults_to_private(monkeypatch, req, privacy, expected):
    calls: list = []
    install(monkeypatch, happy_handler(calls))
    req.privacy = privacy

    youtube.publish(req)

    body = json.loads(calls[0][2].content)
    assert body["status"]["privacyStatus"] == expected


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_is_permanent(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="Invalid Credentials"))

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == youtube.AUTH_USER_MESSAGE
    # Raw body stays in the log message, never in the user message.
    assert "Invalid Credentials" in str(exc_info.value)
    assert "Invalid Credentials" not in exc_info.value.user_message


def test_invalid_request_is_permanent(monkeypatch, req):
    install(monkeypatch, lambda r: httpx.Response(400, text="invalidRequest"))

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == youtube.INVALID_USER_MESSAGE


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_http_failures_are_retryable(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="backend error"))

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is True


def test_timeout_is_retryable(monkeypatch, req):
    def handler(request):
        raise httpx.ConnectTimeout("connect timed out")

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is True


def test_upload_failure_after_init_is_classified(monkeypatch, req):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, headers={"Location": SESSION_URL})
        return httpx.Response(403, text="quotaExceeded-ish forbidden")

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == youtube.AUTH_USER_MESSAGE


def test_missing_session_url_is_retryable(monkeypatch, req):
    install(monkeypatch, lambda r: httpx.Response(200))  # no Location header

    with pytest.raises(PublishError) as exc_info:
        youtube.publish(req)

    assert exc_info.value.retryable is True
