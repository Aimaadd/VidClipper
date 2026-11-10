"""TikTok publisher: Content Posting API direct-post with FILE_UPLOAD.

Flow: creator_info/query (mandatory compliance pre-check that the requested
privacy level is allowed for this creator) -> video/init (declares post_info
+ source_info, returns publish_id and a one-shot upload URL) -> PUT the bytes
(one whole-file chunk <=10MB, 10MB Content-Range chunks above that) -> poll
status/fetch until PUBLISH_COMPLETE.

Note: unaudited API clients are restricted to SELF_ONLY posts on private
accounts until TikTok's app audit passes. The status fetch also does not
return a public post URL for unaudited apps, so external_url falls back to
the creator's profile (or None) with external_id=publish_id.
"""

import math
import time

import httpx

from worker.publish import _http
from worker.publish.base import PublishError, PublishRequest, PublishResult

API_BASE = "https://open.tiktokapis.com"
CREATOR_INFO_PATH = "/v2/post/publish/creator_info/query/"
VIDEO_INIT_PATH = "/v2/post/publish/video/init/"
STATUS_FETCH_PATH = "/v2/post/publish/status/fetch/"

MAX_TITLE_CHARS = 2200

# Chunked FILE_UPLOAD: files above this size are PUT in 10MB chunks (each
# with its own Content-Range); at or below it, one whole-file chunk.
CHUNK_SIZE_BYTES = 10 * 1024 * 1024

# Bounded polling: a post stuck in processing must eventually return so the
# worker's retry handling stays in charge (60 * 5s = 5 minutes max).
STATUS_POLL_INTERVAL_SECONDS = 5.0
STATUS_POLL_MAX_ATTEMPTS = 60

# TikTok wraps errors in {"error": {"code": ...}} with HTTP 200 in some
# flows; these codes are worth a retry, everything else non-"ok" is final.
RETRYABLE_ERROR_CODES = frozenset({"rate_limit_exceeded", "internal_error"})

AUTH_USER_MESSAGE = "Reconnect your TikTok account to publish"
INVALID_USER_MESSAGE = "TikTok rejected this video"
PRIVACY_USER_MESSAGE = "Choose an allowed privacy level"


def _client() -> httpx.Client:
    """Factory indirection so tests can inject an httpx.MockTransport client."""
    return httpx.Client(timeout=_http.REQUEST_TIMEOUT)


def _call(client: httpx.Client, method: str, url: str, *, context: str, **kwargs) -> httpx.Response:
    return _http.request(
        client,
        method,
        url,
        context=context,
        auth_user_message=AUTH_USER_MESSAGE,
        invalid_user_message=INVALID_USER_MESSAGE,
        **kwargs,
    )


def _data_or_raise(resp: httpx.Response, *, context: str) -> dict:
    """Unwrap {"data": ..., "error": {"code": ...}}, raising on error codes."""
    body = resp.json()
    error = body.get("error") or {}
    code = error.get("code")
    if code and code != "ok":
        raise PublishError(
            f"{context}: TikTok error {code}: {resp.text[:_http.BODY_SNIPPET_CHARS]}",
            retryable=code in RETRYABLE_ERROR_CODES,
            user_message=INVALID_USER_MESSAGE,
        )
    return body.get("data") or {}


def publish(req: PublishRequest) -> PublishResult:
    headers = {"Authorization": f"Bearer {req.access_token}"}
    video_size = req.clip_local_path.stat().st_size
    if video_size <= CHUNK_SIZE_BYTES:
        chunk_size = video_size
        total_chunk_count = 1
    else:
        chunk_size = CHUNK_SIZE_BYTES
        total_chunk_count = math.ceil(video_size / chunk_size)
    with _client() as client:
        creator_resp = _call(
            client,
            "POST",
            f"{API_BASE}{CREATOR_INFO_PATH}",
            context="tiktok creator_info",
            headers=headers,
        )
        creator = _data_or_raise(creator_resp, context="tiktok creator_info")
        allowed = creator.get("privacy_level_options") or []
        if req.privacy not in allowed:
            raise PublishError(
                f"tiktok: privacy {req.privacy!r} not in creator options {allowed}",
                retryable=False,
                user_message=PRIVACY_USER_MESSAGE,
            )

        init_resp = _call(
            client,
            "POST",
            f"{API_BASE}{VIDEO_INIT_PATH}",
            context="tiktok video init",
            headers=headers,
            json={
                "post_info": {
                    "title": req.caption[:MAX_TITLE_CHARS],
                    "privacy_level": req.privacy,
                },
                # <=10MB uploads as one whole-file chunk; larger files are
                # split into 10MB chunks so big vertical re-encodes clear
                # TikTok's 64MB single-chunk ceiling.
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": video_size,
                    "chunk_size": chunk_size,
                    "total_chunk_count": total_chunk_count,
                },
            },
        )
        init_data = _data_or_raise(init_resp, context="tiktok video init")
        publish_id = init_data.get("publish_id")
        upload_url = init_data.get("upload_url")
        if not publish_id or not upload_url:
            raise PublishError(
                f"tiktok video init: missing publish_id/upload_url: "
                f"{init_resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=True,
            )

        # Sequential per-chunk PUTs, read from disk chunk by chunk so a large
        # clip is never held in memory whole.
        with req.clip_local_path.open("rb") as fh:
            for index in range(total_chunk_count):
                start = index * chunk_size
                chunk = fh.read(chunk_size)
                end = start + len(chunk) - 1
                _call(
                    client,
                    "PUT",
                    upload_url,
                    context="tiktok video upload",
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Range": f"bytes {start}-{end}/{video_size}",
                    },
                    content=chunk,
                )

        _wait_for_publish(client, headers, publish_id)

        username = creator.get("creator_username")
    return PublishResult(
        external_url=f"https://www.tiktok.com/@{username}" if username else None,
        external_id=publish_id,
    )


def _wait_for_publish(client: httpx.Client, headers: dict, publish_id: str) -> None:
    for attempt in range(STATUS_POLL_MAX_ATTEMPTS):
        resp = _call(
            client,
            "POST",
            f"{API_BASE}{STATUS_FETCH_PATH}",
            context="tiktok status fetch",
            headers=headers,
            json={"publish_id": publish_id},
        )
        data = _data_or_raise(resp, context="tiktok status fetch")
        status = data.get("status")
        if status == "PUBLISH_COMPLETE":
            return
        if status == "FAILED":
            raise PublishError(
                f"tiktok publish failed: {resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=False,
                user_message=INVALID_USER_MESSAGE,
            )
        if attempt < STATUS_POLL_MAX_ATTEMPTS - 1:
            time.sleep(STATUS_POLL_INTERVAL_SECONDS)
    raise PublishError("tiktok publish status polling timed out", retryable=True)
