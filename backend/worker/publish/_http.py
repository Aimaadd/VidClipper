"""Shared HTTP plumbing for publishers.

Maps transport failures and HTTP status codes onto the PublishError contract
(base.py): timeouts / connection errors / 429 / 5xx are retryable; 401/403
(auth or missing scope) and other 4xx (invalid media/params, ineligible
account) are permanent. Raw response bodies go into the exception message for
logs only — never into user_message.
"""

import httpx

from worker.publish.base import PublishError

# Publishers upload multi-MB video payloads; the read/write budget must cover
# a full chunk transfer on a slow link, not just a JSON round-trip.
REQUEST_TIMEOUT = httpx.Timeout(30.0, read=300.0, write=300.0)

# Cap the response body kept in log messages so an HTML error page from a
# proxy/CDN doesn't flood the logs.
BODY_SNIPPET_CHARS = 500


def error_for_response(
    resp: httpx.Response,
    *,
    context: str,
    auth_user_message: str,
    invalid_user_message: str,
) -> PublishError:
    """Classify a non-2xx response per the PublishError contract."""
    message = f"{context}: HTTP {resp.status_code}: {resp.text[:BODY_SNIPPET_CHARS]}"
    if resp.status_code == 429 or resp.status_code >= 500:
        return PublishError(message, retryable=True)
    if resp.status_code in (401, 403):
        return PublishError(message, retryable=False, user_message=auth_user_message)
    return PublishError(message, retryable=False, user_message=invalid_user_message)


def request(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    context: str,
    auth_user_message: str,
    invalid_user_message: str,
    **kwargs,
) -> httpx.Response:
    """One HTTP call; returns the 2xx response or raises PublishError."""
    try:
        resp = client.request(method, url, **kwargs)
    except httpx.TimeoutException as exc:
        raise PublishError(f"{context}: timeout: {exc}", retryable=True) from exc
    except httpx.TransportError as exc:
        raise PublishError(f"{context}: connection error: {exc}", retryable=True) from exc
    if resp.is_success:
        return resp
    raise error_for_response(
        resp,
        context=context,
        auth_user_message=auth_user_message,
        invalid_user_message=invalid_user_message,
    )
