"""TikTok publisher tests: creator_info gate, init, upload PUT, status poll."""

import json

import httpx
import pytest

from worker.publish import tiktok
from worker.publish.base import PublishError, PublishRequest

UPLOAD_URL = "https://upload.tiktokapis.example/upload/u1"


@pytest.fixture()
def req(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"tiktok-bytes")
    return PublishRequest(
        clip_local_path=clip,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="ignored by tiktok",
        caption="my tiktok caption",
        privacy="SELF_ONLY",
        access_token="tt-token",
    )


@pytest.fixture()
def no_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(tiktok.time, "sleep", lambda s: sleeps.append(s))
    return sleeps


def install(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tiktok, "_client", lambda: httpx.Client(transport=transport))


def ok(data: dict) -> httpx.Response:
    return httpx.Response(200, json={"data": data, "error": {"code": "ok", "message": ""}})


class HappyAPI:
    def __init__(self, statuses=("PUBLISH_COMPLETE",), privacy_options=None, username="creator1"):
        self.calls: list[str] = []
        self.requests: list[httpx.Request] = []
        self.statuses = list(statuses)
        self.privacy_options = privacy_options or ["SELF_ONLY", "PUBLIC_TO_EVERYONE"]
        self.username = username

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == tiktok.CREATOR_INFO_PATH:
            self.calls.append("creator_info")
            return ok(
                {
                    "privacy_level_options": self.privacy_options,
                    "creator_username": self.username,
                }
            )
        if path == tiktok.VIDEO_INIT_PATH:
            self.calls.append("init")
            return ok({"publish_id": "pub123", "upload_url": UPLOAD_URL})
        if str(request.url) == UPLOAD_URL:
            self.calls.append("upload")
            return httpx.Response(201)
        if path == tiktok.STATUS_FETCH_PATH:
            self.calls.append("status")
            return ok({"status": self.statuses.pop(0)})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")


def test_happy_path_full_flow(monkeypatch, req, no_sleep):
    api = HappyAPI(statuses=["PROCESSING_UPLOAD", "PUBLISH_COMPLETE"])
    install(monkeypatch, api)

    result = tiktok.publish(req)

    assert result.external_id == "pub123"
    assert result.external_url == "https://www.tiktok.com/@creator1"
    assert api.calls == ["creator_info", "init", "upload", "status", "status"]

    creator_req = api.requests[0]
    assert creator_req.headers["Authorization"] == "Bearer tt-token"

    init_body = json.loads(api.requests[1].content)
    assert init_body["post_info"] == {
        "title": "my tiktok caption",
        "privacy_level": "SELF_ONLY",
    }
    assert init_body["source_info"] == {
        "source": "FILE_UPLOAD",
        "video_size": 12,
        "chunk_size": 12,
        "total_chunk_count": 1,
    }

    upload_req = api.requests[2]
    assert upload_req.method == "PUT"
    assert upload_req.content == b"tiktok-bytes"
    assert upload_req.headers["Content-Type"] == "video/mp4"
    assert upload_req.headers["Content-Range"] == "bytes 0-11/12"

    assert no_sleep == [tiktok.STATUS_POLL_INTERVAL_SECONDS]


def test_file_over_10mb_uploads_in_10mb_chunks(monkeypatch, tmp_path, no_sleep):
    chunk = tiktok.CHUNK_SIZE_BYTES  # 10 MiB
    payload = b"a" * chunk + b"b" * chunk + b"c" * (5 * 1024 * 1024)  # 25 MiB
    clip = tmp_path / "big-clip.mp4"
    clip.write_bytes(payload)
    big_req = PublishRequest(
        clip_local_path=clip,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="ignored by tiktok",
        caption="big clip",
        privacy="SELF_ONLY",
        access_token="tt-token",
    )
    api = HappyAPI()
    install(monkeypatch, api)

    result = tiktok.publish(big_req)

    assert result.external_id == "pub123"
    assert api.calls == ["creator_info", "init", "upload", "upload", "upload", "status"]

    init_body = json.loads(api.requests[1].content)
    assert init_body["source_info"] == {
        "source": "FILE_UPLOAD",
        "video_size": len(payload),
        "chunk_size": chunk,
        "total_chunk_count": 3,
    }

    puts = api.requests[2:5]
    total = len(payload)
    assert [p.headers["Content-Range"] for p in puts] == [
        f"bytes 0-{chunk - 1}/{total}",
        f"bytes {chunk}-{2 * chunk - 1}/{total}",
        f"bytes {2 * chunk}-{total - 1}/{total}",
    ]
    assert all(p.method == "PUT" for p in puts)
    assert all(p.headers["Content-Type"] == "video/mp4" for p in puts)
    # Chunks reassemble to the exact original bytes.
    assert b"".join(p.content for p in puts) == payload


def test_file_at_exactly_10mb_stays_single_chunk(monkeypatch, tmp_path, no_sleep):
    payload = b"x" * tiktok.CHUNK_SIZE_BYTES
    clip = tmp_path / "edge-clip.mp4"
    clip.write_bytes(payload)
    edge_req = PublishRequest(
        clip_local_path=clip,
        clip_public_url="https://cdn.test/clips/c1.mp4",
        title="ignored by tiktok",
        caption="edge clip",
        privacy="SELF_ONLY",
        access_token="tt-token",
    )
    api = HappyAPI()
    install(monkeypatch, api)

    tiktok.publish(edge_req)

    init_body = json.loads(api.requests[1].content)
    assert init_body["source_info"]["chunk_size"] == len(payload)
    assert init_body["source_info"]["total_chunk_count"] == 1
    assert api.calls.count("upload") == 1


def test_no_username_gives_no_external_url(monkeypatch, req, no_sleep):
    api = HappyAPI(username=None)
    install(monkeypatch, api)

    result = tiktok.publish(req)

    assert result.external_url is None
    assert result.external_id == "pub123"


def test_privacy_not_in_creator_options_is_permanent(monkeypatch, req):
    api = HappyAPI(privacy_options=["PUBLIC_TO_EVERYONE"])
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == "Choose an allowed privacy level"
    assert api.calls == ["creator_info"]  # stops before init/upload


def test_caption_is_truncated_to_title_limit(monkeypatch, req, no_sleep):
    api = HappyAPI()
    install(monkeypatch, api)
    req.caption = "z" * 5000

    tiktok.publish(req)

    init_body = json.loads(api.requests[1].content)
    assert len(init_body["post_info"]["title"]) == tiktok.MAX_TITLE_CHARS


def test_status_failed_is_permanent(monkeypatch, req, no_sleep):
    api = HappyAPI(statuses=["FAILED"])
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == tiktok.INVALID_USER_MESSAGE


def test_status_poll_timeout_is_retryable(monkeypatch, req, no_sleep):
    monkeypatch.setattr(tiktok, "STATUS_POLL_MAX_ATTEMPTS", 3)
    api = HappyAPI(statuses=["PROCESSING_UPLOAD"] * 10)
    install(monkeypatch, api)

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is True
    assert "timed out" in str(exc_info.value)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_is_permanent(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="access_token_invalid raw"))

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is False
    assert exc_info.value.user_message == tiktok.AUTH_USER_MESSAGE
    assert "access_token_invalid raw" not in exc_info.value.user_message


@pytest.mark.parametrize("status", [429, 500, 502])
def test_transient_http_failures_are_retryable(monkeypatch, req, status):
    install(monkeypatch, lambda r: httpx.Response(status, text="try later"))

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is True


def test_timeout_is_retryable(monkeypatch, req):
    def handler(request):
        raise httpx.ConnectError("connection refused")

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is True


def test_body_error_code_spam_risk_is_permanent(monkeypatch, req):
    def handler(request):
        return httpx.Response(
            200,
            json={"data": {}, "error": {"code": "spam_risk_too_many_posts", "message": "nope"}},
        )

    install(monkeypatch, handler)

    with pytest.raises(PublishError) as exc_info:
        tiktok.publish(req)

    assert exc_info.value.retryable is False
