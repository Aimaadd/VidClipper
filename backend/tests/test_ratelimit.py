"""Sliding-window limiter unit tests + resolve endpoint rate limiting (P0-3)."""

import pytest

from app.ratelimit import SlidingWindowLimiter, reset_all_limiters

RESOLVE_URL = "/api/videos/resolve"
WATCH_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    reset_all_limiters()
    yield
    reset_all_limiters()


@pytest.fixture()
def fake_fetch(monkeypatch):
    monkeypatch.setattr(
        "app.routes.videos.fetch_metadata",
        lambda url, timeout=None: {"id": "dQw4w9WgXcQ", "title": "t", "duration": 10.0},
    )


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestSlidingWindowLimiter:
    def test_allows_up_to_limit_then_blocks(self):
        clock = FakeClock()
        limiter = SlidingWindowLimiter(window_seconds=60, clock=clock)
        for _ in range(3):
            assert limiter.check("k", 3) is None
        retry_after = limiter.check("k", 3)
        assert retry_after == pytest.approx(60)

    def test_retry_after_shrinks_as_time_passes(self):
        clock = FakeClock()
        limiter = SlidingWindowLimiter(window_seconds=60, clock=clock)
        for _ in range(2):
            limiter.check("k", 2)
        clock.now += 45
        assert limiter.check("k", 2) == pytest.approx(15)

    def test_window_slides_and_frees_capacity(self):
        clock = FakeClock()
        limiter = SlidingWindowLimiter(window_seconds=60, clock=clock)
        limiter.check("k", 2)
        clock.now += 30
        limiter.check("k", 2)
        clock.now += 31  # first hit is now outside the window
        assert limiter.check("k", 2) is None
        assert limiter.check("k", 2) is not None

    def test_keys_are_independent(self):
        clock = FakeClock()
        limiter = SlidingWindowLimiter(window_seconds=60, clock=clock)
        assert limiter.check("a", 1) is None
        assert limiter.check("a", 1) is not None
        assert limiter.check("b", 1) is None

    def test_reset_clears_state(self):
        limiter = SlidingWindowLimiter(window_seconds=60, clock=FakeClock())
        limiter.check("k", 1)
        assert limiter.check("k", 1) is not None
        limiter.reset()
        assert limiter.check("k", 1) is None


class TestResolveEndpointRateLimit:
    def test_eleventh_request_from_same_ip_is_429_with_retry_after(self, client, fake_fetch):
        headers = {"X-Forwarded-For": "203.0.113.5"}
        for _ in range(10):
            resp = client.post(RESOLVE_URL, json={"url": WATCH_URL}, headers=headers)
            assert resp.status_code == 200
        resp = client.post(RESOLVE_URL, json={"url": WATCH_URL}, headers=headers)
        assert resp.status_code == 429
        assert int(resp.headers["Retry-After"]) >= 1

    def test_different_ips_have_independent_budgets(self, client, fake_fetch):
        for _ in range(10):
            client.post(
                RESOLVE_URL, json={"url": WATCH_URL}, headers={"X-Forwarded-For": "203.0.113.5"}
            )
        blocked = client.post(
            RESOLVE_URL, json={"url": WATCH_URL}, headers={"X-Forwarded-For": "203.0.113.5"}
        )
        assert blocked.status_code == 429
        other = client.post(
            RESOLVE_URL, json={"url": WATCH_URL}, headers={"X-Forwarded-For": "198.51.100.7"}
        )
        assert other.status_code == 200

    def test_last_forwarded_for_entry_wins(self, client, fake_fetch):
        # The ALB appends the true peer as the LAST entry; earlier entries
        # are client-supplied. Spoofing the leading entries must not create
        # fresh budgets.
        for i in range(10):
            client.post(
                RESOLVE_URL,
                json={"url": WATCH_URL},
                headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.5"},
            )
        resp = client.post(
            RESOLVE_URL,
            json={"url": WATCH_URL},
            headers={"X-Forwarded-For": "10.9.9.9, 203.0.113.5"},
        )
        assert resp.status_code == 429

    def test_garbage_forwarded_for_falls_back_to_peer(self, client, fake_fetch):
        # A non-IP last entry must not become a rate-limit key.
        for _ in range(10):
            client.post(
                RESOLVE_URL,
                json={"url": WATCH_URL},
                headers={"X-Forwarded-For": "not-an-ip"},
            )
        resp = client.post(
            RESOLVE_URL,
            json={"url": WATCH_URL},
            headers={"X-Forwarded-For": "still-not-an-ip"},
        )
        # Both fall back to the same test-client peer address -> one budget.
        assert resp.status_code == 429
