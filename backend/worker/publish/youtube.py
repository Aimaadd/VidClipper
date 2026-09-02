"""YouTube publisher: resumable upload via the Data API v3 videos.insert.

Two-step resumable flow: POST the metadata to get a session URL from the
Location header, then PUT the video bytes to that URL. A vertical clip
<= 3 minutes is surfaced as a Short automatically — no separate endpoint.

Note: while the OAuth app is unverified, Google forces uploads to private
regardless of the privacyStatus we send.
"""

import httpx

from worker.publish import _http
from worker.publish.base import PublishError, PublishRequest, PublishResult

UPLOAD_INIT_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

# Everything that isn't explicitly public stays private ("unlisted" is not a
# privacy the product exposes today).
PRIVACY_STATUS = {"public": "public", "private": "private"}

AUTH_USER_MESSAGE = "Reconnect your YouTube account to publish"
INVALID_USER_MESSAGE = "YouTube rejected this video"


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


def publish(req: PublishRequest) -> PublishResult:
    metadata = {
        "snippet": {"title": req.title, "description": req.caption},
        "status": {"privacyStatus": PRIVACY_STATUS.get(req.privacy, "private")},
    }
    headers = {"Authorization": f"Bearer {req.access_token}"}
    with _client() as client:
        init_resp = _call(
            client,
            "POST",
            UPLOAD_INIT_URL,
            context="youtube resumable init",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={**headers, "X-Upload-Content-Type": "video/mp4"},
            json=metadata,
        )
        session_url = init_resp.headers.get("location")
        if not session_url:
            raise PublishError(
                "youtube resumable init: 2xx response without a Location header",
                retryable=True,
            )
        upload_resp = _call(
            client,
            "PUT",
            session_url,
            context="youtube video upload",
            headers={**headers, "Content-Type": "video/mp4"},
            content=req.clip_local_path.read_bytes(),
        )
    video_id = upload_resp.json().get("id")
    if not video_id:
        raise PublishError(
            f"youtube video upload: no video id in response: "
            f"{upload_resp.text[:_http.BODY_SNIPPET_CHARS]}",
            retryable=True,
        )
    return PublishResult(
        external_url=f"https://www.youtube.com/watch?v={video_id}",
        external_id=video_id,
    )
