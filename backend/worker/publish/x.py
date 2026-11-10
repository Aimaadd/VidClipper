"""X (Twitter) publisher: v2 chunked media upload, then a tweet with the media.

Flow: INIT (declares size/type/category) -> APPEND (4MB chunks) -> FINALIZE.
When FINALIZE returns processing_info the media is transcoding server-side;
poll STATUS until succeeded/failed. Finally POST /2/tweets referencing the
media id. X has no per-tweet privacy setting, so req.privacy is ignored.
"""

import time

import httpx

from worker.publish import _http
from worker.publish.base import PublishError, PublishRequest, PublishResult

MEDIA_UPLOAD_URL = "https://api.x.com/2/media/upload"
TWEET_URL = "https://api.x.com/2/tweets"

CHUNK_SIZE_BYTES = 4 * 1024 * 1024

# Server-side processing polling bounds: a stuck job must return so the
# worker's retry handling stays in charge, not an infinite poll loop.
PROCESSING_POLL_MAX_ATTEMPTS = 30
# check_after_secs comes from the API; cap it so one weird response can't
# make a single wait consume the whole visibility timeout.
PROCESSING_POLL_MAX_WAIT_SECONDS = 15.0
PROCESSING_POLL_DEFAULT_WAIT_SECONDS = 2.0

AUTH_USER_MESSAGE = "Reconnect your X account to publish"
INVALID_USER_MESSAGE = "X rejected this video"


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


def _payload_data(resp: httpx.Response) -> dict:
    """X v2 wraps payloads in {"data": {...}}; tolerate the bare form too."""
    body = resp.json()
    data = body.get("data", body) if isinstance(body, dict) else {}
    return data if isinstance(data, dict) else {}


def _media_id(data: dict) -> str | None:
    return data.get("id") or data.get("media_id_string") or data.get("media_id")


def _wait_for_processing(
    client: httpx.Client, headers: dict, media_id: str, processing_info: dict
) -> None:
    for _ in range(PROCESSING_POLL_MAX_ATTEMPTS):
        state = processing_info.get("state")
        if state == "succeeded":
            return
        if state == "failed":
            raise PublishError(
                f"x media processing failed: {processing_info}",
                retryable=False,
                user_message=INVALID_USER_MESSAGE,
            )
        wait = min(
            float(processing_info.get("check_after_secs", PROCESSING_POLL_DEFAULT_WAIT_SECONDS)),
            PROCESSING_POLL_MAX_WAIT_SECONDS,
        )
        time.sleep(wait)
        resp = _call(
            client,
            "GET",
            MEDIA_UPLOAD_URL,
            context="x media STATUS",
            headers=headers,
            params={"command": "STATUS", "media_id": media_id},
        )
        processing_info = _payload_data(resp).get("processing_info") or {"state": "succeeded"}
    raise PublishError("x media processing timed out", retryable=True)


def publish(req: PublishRequest) -> PublishResult:
    headers = {"Authorization": f"Bearer {req.access_token}"}
    video_bytes = req.clip_local_path.read_bytes()
    with _client() as client:
        init_resp = _call(
            client,
            "POST",
            MEDIA_UPLOAD_URL,
            context="x media INIT",
            headers=headers,
            data={
                "command": "INIT",
                "media_type": "video/mp4",
                "total_bytes": str(len(video_bytes)),
                "media_category": "tweet_video",
            },
        )
        media_id = _media_id(_payload_data(init_resp))
        if not media_id:
            raise PublishError(
                f"x media INIT: no media id in response: "
                f"{init_resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=True,
            )

        for segment_index, offset in enumerate(range(0, len(video_bytes), CHUNK_SIZE_BYTES)):
            chunk = video_bytes[offset : offset + CHUNK_SIZE_BYTES]
            _call(
                client,
                "POST",
                MEDIA_UPLOAD_URL,
                context=f"x media APPEND segment {segment_index}",
                headers=headers,
                data={
                    "command": "APPEND",
                    "media_id": media_id,
                    "segment_index": str(segment_index),
                },
                files={"media": chunk},
            )

        finalize_resp = _call(
            client,
            "POST",
            MEDIA_UPLOAD_URL,
            context="x media FINALIZE",
            headers=headers,
            data={"command": "FINALIZE", "media_id": media_id},
        )
        processing_info = _payload_data(finalize_resp).get("processing_info")
        if processing_info:
            _wait_for_processing(client, headers, media_id, processing_info)

        tweet_resp = _call(
            client,
            "POST",
            TWEET_URL,
            context="x create tweet",
            headers=headers,
            json={"text": req.caption, "media": {"media_ids": [str(media_id)]}},
        )
    tweet_id = _payload_data(tweet_resp).get("id")
    if not tweet_id:
        raise PublishError(
            f"x create tweet: no tweet id in response: "
            f"{tweet_resp.text[:_http.BODY_SNIPPET_CHARS]}",
            retryable=True,
        )
    return PublishResult(
        external_url=f"https://x.com/i/status/{tweet_id}",
        external_id=str(tweet_id),
    )
