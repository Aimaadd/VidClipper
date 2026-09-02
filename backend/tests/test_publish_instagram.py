"""Instagram publisher tests: container create, status poll, media_publish."""

import httpx
import pytest

from worker.publish import instagram
from worker.publish.base import PublishError, PublishRequest

ACCOUNT_ID = "1789"
PERMALINK = "https://www.instagram.com/reel/AbCdEf/"


@pytest.fixture()
def req():
    # No local file: Instagram pulls the clip from the public URL.
    return PublishRequest(
        clip_local_path=None,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="ignored by instagram",
        caption="reel caption",
        privacy="public",
        access_token="ig-token",
        account_id=ACCOUNT_ID,
    )


@pytest.fixture()
def no_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(instagram.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def install(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(instagram, "_client", lambda: httpx.Client(transport=transport))


class HappyAPI:
    def __init__(self, statuses=("FINISHED",), permalink=PERMALINK):
        self.calls: list[str] = []
        self.requests: list[httpx.Request] = []
        self.statuses = list(statuses)
        self.permalink = permalink

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "POST" and path.endswith(f"/{ACCOUNT_ID}/media"):
            self.calls.append("create_container")
            return httpx.Response(200, json={"id": "cont1"})
        if request.method == "GET" and path.endswith("/cont1"):
            self.calls.append("status")
            return httpx.Response(200, json={"status_code": self.statuses.pop(0)})
        if request.method == "POST" and path.endswith(f"/{ACCOUNT_ID}/media_publish"):
            self.calls.append("publish")
            return httpx.Response(200, json={"id": "media9"})
        if request.method == "GET" and path.endswith("/media9"):
            self.calls.append("permalink")
            if self.permalink is None:
                return httpx.Response(400, text="permalink unavailable")
            return httpx.Response(200, json={"permalink": self.permalink, "id": "media9"})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")


def test_happy_path_full_flow(monkeypatch, req, no_sleep):
    api = HappyAPI(statuses=["IN_PROGRESS", "FINISHED"])
    install(monkeypatch, api)

    result = instagram.publish(req)

    assert result.external_id == "media9"
    assert result.external_url == PERMALINK
    assert api.calls == ["create_container", "status", "status", "publish", "permalink"]

    create = api.requests[0]
    assert create.headers["Authorization"] == "Bearer ig-token"
    assert b"media_type=REELS" in create.content
    assert b"https%3A%2F%2Fcdn.test%2Fclips%2Fc1.mp4" in create.content  # clip_public_url
    assert b"share_to_feed=true" in create.content

    publish_req = api.requests[3]
    assert b"creation_id=cont1" in publish_req.content

    assert no_sleep == [instagram.STATUS_POLL_INTERVAL_SECONDS]


def test_permalink_lookup_failure_falls_back_to_constructed_url(monkeypatch, req, no_sleep):
    api = HappyAPI(permalink=None)
    install(monkeypatch, api)

    result = instagram.publish(req)

    assert result.external_url == "https://www.instagram.com/reel/media9"
    assert result.external_id == "media9"


def test_missing_account_id_is_permanent(monkeypatch, req):
    def handler(request):
        raise AssertionError("no HTTP call expected")

    install(monkeypatch, handler)
    req.account_id = None

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == instagram.AUTH_USER_MESSAGE


def test_container_error_is_permanent(monkeypatch, req, no_sleep):
    api = HappyAPI(statuses=["IN_PROGRESS", "ERROR"])
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == instagram.INVALID_USER_MESSAGE


def test_container_poll_timeout_is_retryable(monkeypatch, req, no_sleep):
    monkeypatch.setattr(instagram, "STATUS_POLL_MAX_ATTEMPTS", 3)
    api = HappyAPI(statuses=["IN_PROGRESS"] * 10)
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is True
    assert "timed out" in str(exc_info.value)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_is_permanent(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="OAuthException raw body"))

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == instagram.AUTH_USER_MESSAGE
    assert "OAuthException raw body" not in exc_info.value.user_message


def test_invalid_media_is_permanent(monkeypatch, req):
    install(monkeypatch, lambda r: httpx.Response(400, text="Invalid video format"))

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == instagram.INVALID_USER_MESSAGE


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_http_failures_are_retryable(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="please retry"))

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is True


def test_timeout_is_retryable(monkeypatch, req):
    def handler(request):
        raise httpx.ReadTimeout("read timed out")

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        instagram.publish(req)

    assert exc_info.value.retryable is True
