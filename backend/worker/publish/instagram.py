"""Instagram publisher: Graph API Reels via a media container.

Pull-based: Instagram fetches the video from req.clip_public_url, so
nothing is uploaded from the worker. Instagram Login apps cannot use
Meta's resumable upload, so the clip URL (MEDIA_PUBLIC_URL, else
API_PUBLIC_URL) must be publicly reachable over HTTPS. Flow: create a
REELS container -> poll its status_code until FINISHED -> media_publish.

Requires an Instagram Business/Creator account (req.account_id is the IG
business account id from the first-party connect flow). Instagram enforces a
100 posts / 24h limit per account.
"""

import time

import httpx

from worker.publish import _http
from worker.publish.base import PublishError, PublishRequest, PublishResult

GRAPH_BASE = "https://graph.instagram.com/v21.0"

# Bounded container polling: Instagram transcodes the pulled video; a stuck
# container must eventually return (60 * 5s = 5 minutes max) so the
# worker's retry handling stays in charge.
STATUS_POLL_INTERVAL_SECONDS = 5.0
STATUS_POLL_MAX_ATTEMPTS = 60

AUTH_USER_MESSAGE = "Reconnect your Instagram account to publish"
INVALID_USER_MESSAGE = "Instagram rejected this video"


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
    if not req.account_id:
        raise PublishError(
            "instagram: no business account id on the connection",
            retryable=False,
            user_message=AUTH_USER_MESSAGE,
        )
    headers = {"Authorization": f"Bearer {req.access_token}"}
    with _client() as client:
        container_resp = _call(
            client,
            "POST",
            f"{GRAPH_BASE}/{req.account_id}/media",
            context="instagram create container",
            headers=headers,
            data={
                "media_type": "REELS",
                "video_url": req.clip_public_url,
                "caption": req.caption,
                "share_to_feed": "true",
            },
        )
        container_id = container_resp.json().get("id")
        if not container_id:
            raise PublishError(
                f"instagram create container: no id in response: "
                f"{container_resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=True,
            )

        _wait_for_container(client, headers, container_id)

        publish_resp = _call(
            client,
            "POST",
            f"{GRAPH_BASE}/{req.account_id}/media_publish",
            context="instagram media publish",
            headers=headers,
            data={"creation_id": container_id},
        )
        media_id = publish_resp.json().get("id")
        if not media_id:
            raise PublishError(
                f"instagram media publish: no id in response: "
                f"{publish_resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=True,
            )

        # The permalink is cosmetic: the reel is live at this point, so a
        # failed lookup falls back to a constructed URL instead of failing
        # (and re-publishing) the whole job.
        permalink = None
        try:
            permalink_resp = _call(
                client,
                "GET",
                f"{GRAPH_BASE}/{media_id}",
                context="instagram permalink lookup",
                headers=headers,
                params={"fields": "permalink"},
            )
            permalink = permalink_resp.json().get("permalink")
        except PublishError:
            pass

    return PublishResult(
        external_url=permalink or f"https://www.instagram.com/reel/{media_id}",
        external_id=str(media_id),
    )


def _wait_for_container(client: httpx.Client, headers: dict, container_id: str) -> None:
    for attempt in range(STATUS_POLL_MAX_ATTEMPTS):
        resp = _call(
            client,
            "GET",
            f"{GRAPH_BASE}/{container_id}",
            context="instagram container status",
            headers=headers,
            params={"fields": "status_code"},
        )
        status = resp.json().get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise PublishError(
                f"instagram container {status}: {resp.text[:_http.BODY_SNIPPET_CHARS]}",
                retryable=False,
                user_message=INVALID_USER_MESSAGE,
            )
        if attempt < STATUS_POLL_MAX_ATTEMPTS - 1:
            time.sleep(STATUS_POLL_INTERVAL_SECONDS)
    raise PublishError("instagram container polling timed out", retryable=True)
