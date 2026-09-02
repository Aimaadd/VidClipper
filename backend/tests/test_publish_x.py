"""X publisher tests: chunked media upload, processing poll, tweet creation."""

import httpx
import pytest

from worker.publish import x
from worker.publish.base import PublishError, PublishRequest


@pytest.fixture()
def req(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x-video-bytes")
    return PublishRequest(
        clip_local_path=clip,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="ignored by X",
        caption="tweet text",
        privacy="public",  # not applicable to X, must be ignored
        access_token="x-token",
    )


@pytest.fixture()
def no_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(x.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def install(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(x, "_client", lambda: httpx.Client(transport=transport))


def command_of(request: httpx.Request) -> str:
    """INIT/APPEND/FINALIZE from form content, STATUS from query params."""
    if request.url.params.get("command"):
        return request.url.params["command"]
    for cmd in (b"INIT", b"APPEND", b"FINALIZE"):
        if cmd in request.content:
            return cmd.decode()
    return "?"


class HappyAPI:
    """Scripted X API: INIT -> APPEND* -> FINALIZE (-> STATUS*) -> tweet."""

    def __init__(self, finalize_processing=None, status_states=()):
        self.calls: list[tuple[str, str]] = []
        self.requests: list[httpx.Request] = []
        self.finalize_processing = finalize_processing
        self.status_states = list(status_states)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == x.TWEET_URL:
            self.calls.append(("POST", "tweet"))
            return httpx.Response(201, json={"data": {"id": "t99"}})
        cmd = command_of(request)
        self.calls.append((request.method, cmd))
        if cmd == "INIT":
            return httpx.Response(200, json={"data": {"id": "m1"}})
        if cmd == "APPEND":
            return httpx.Response(204)
        if cmd == "FINALIZE":
            data = {"id": "m1"}
            if self.finalize_processing is not None:
                data["processing_info"] = self.finalize_processing
            return httpx.Response(200, json={"data": data})
        if cmd == "STATUS":
            state = self.status_states.pop(0)
            return httpx.Response(200, json={"data": {"processing_info": state}})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")


def test_happy_path_without_processing(monkeypatch, req, no_sleep):
    api = HappyAPI()
    install(monkeypatch, api)

    result = x.publish(req)

    assert result.external_id == "t99"
    assert result.external_url == "https://x.com/i/status/t99"
    assert api.calls == [
        ("POST", "INIT"),
        ("POST", "APPEND"),
        ("POST", "FINALIZE"),
        ("POST", "tweet"),
    ]
    init = api.requests[0]
    assert init.headers["Authorization"] == "Bearer x-token"
    assert b"media_category" in init.content and b"tweet_video" in init.content
    tweet = api.requests[-1]
    assert b"tweet text" in tweet.content and b"m1" in tweet.content
    assert no_sleep == []


def test_large_file_is_appended_in_chunks(monkeypatch, req, no_sleep):
    monkeypatch.setattr(x, "CHUNK_SIZE_BYTES", 5)
    req.clip_local_path.write_bytes(b"0123456789ab")  # 12 bytes -> 3 chunks
    api = HappyAPI()
    install(monkeypatch, api)

    x.publish(req)

    appends = [c for c in api.calls if c[1] == "APPEND"]
    assert len(appends) == 3
    segment_bodies = [r.content for r in api.requests if b"APPEND" in r.content]
    assert b"segment_index" in segment_bodies[0]


def test_processing_poll_until_succeeded(monkeypatch, req, no_sleep):
    api = HappyAPI(
        finalize_processing={"state": "pending", "check_after_secs": 1},
        status_states=[
            {"state": "in_progress", "check_after_secs": 2},
            {"state": "succeeded"},
        ],
    )
    install(monkeypatch, api)

    result = x.publish(req)

    assert result.external_id == "t99"
    assert ("GET", "STATUS") in api.calls
    assert no_sleep == [1.0, 2.0]  # honors check_after_secs


def test_processing_failed_is_permanent(monkeypatch, req, no_sleep):
    api = HappyAPI(
        finalize_processing={"state": "pending", "check_after_secs": 1},
        status_states=[{"state": "failed", "error": {"message": "InvalidMedia"}}],
    )
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        x.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == x.INVALID_USER_MESSAGE


def test_processing_poll_timeout_is_retryable(monkeypatch, req, no_sleep):
    monkeypatch.setattr(x, "PROCESSING_POLL_MAX_ATTEMPTS", 3)
    api = HappyAPI(
        finalize_processing={"state": "pending", "check_after_secs": 1},
        status_states=[{"state": "in_progress", "check_after_secs": 1}] * 10,
    )
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        x.publish(req)

    assert exc_info.value.retryable is True
    assert "timed out" in str(exc_info.value)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_is_permanent(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="Unauthorized raw body"))

    with pytest.raises(PublishError) as exc_info:
        x.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == x.AUTH_USER_MESSAGE
    assert "Unauthorized raw body" not in exc_info.value.user_message


@pytest.mark.parametrize("status", [429, 500, 503])
def test_transient_http_failures_are_retryable(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="over capacity"))

    with pytest.raises(PublishError) as exc_info:
        x.publish(req)

    assert exc_info.value.retryable is True


def test_timeout_is_retryable(monkeypatch, req):
    def handler(request):
        raise httpx.ReadTimeout("read timed out")

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        x.publish(req)

    assert exc_info.value.retryable is True
