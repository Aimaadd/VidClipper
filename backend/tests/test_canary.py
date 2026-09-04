"""Tests for worker/canary.py (prod-side canary, P2).

fetch_metadata, extract_clip and boto3 are all mocked: these tests pin the
metric contract (namespace/name/dimension/values) and the exit-code policy
(twitch/kick never fail the run; youtube fails it only on non-bot-check
errors), not the network paths themselves.
"""

from pathlib import Path

import pytest

from worker import canary
from worker.clipper import ClipExtractionError, ExtractionResult


class FakeCloudWatch:
    def __init__(self):
        self.calls: list[dict] = []

    def put_metric_data(self, Namespace, MetricData):
        self.calls.append({"Namespace": Namespace, "MetricData": MetricData})


@pytest.fixture()
def cloudwatch(monkeypatch):
    fake = FakeCloudWatch()
    monkeypatch.setattr(canary.boto3, "client", lambda *args, **kwargs: fake)
    return fake


def patch_probes(monkeypatch, failures: dict[str, BaseException] | None = None):
    """Mock fetch_metadata (always fine) and extract_clip (fails per-platform
    with the given exception). Returns the recorded extract calls."""
    failures = failures or {}
    extract_calls: list[dict] = []

    monkeypatch.setattr(
        canary, "fetch_metadata", lambda url, timeout=None: {"id": "x", "duration": 19.0}
    )

    def fake_extract(url, start, end, output_dir, timeout=600, platform=None, **kwargs):
        extract_calls.append(
            {"url": url, "start": start, "end": end, "platform": platform}
        )
        if platform in failures:
            raise failures[platform]
        output = Path(output_dir) / "clip.mp4"
        output.write_bytes(b"\x00")
        return ExtractionResult(
            output=output,
            mode="copy",
            download_seconds=1.0,
            process_seconds=0.1,
            output_bytes=1,
        )

    monkeypatch.setattr(canary, "extract_clip", fake_extract)
    return extract_calls


def metric_values(cloudwatch) -> dict[str, float]:
    values: dict[str, float] = {}
    for call in cloudwatch.calls:
        assert call["Namespace"] == "VidClipper/Canary"
        (datum,) = call["MetricData"]
        assert datum["MetricName"] == "ProbeSuccess"
        (dim,) = datum["Dimensions"]
        assert dim["Name"] == "Platform"
        values[dim["Value"]] = datum["Value"]
    return values


def test_all_platforms_green_emits_success_metrics(monkeypatch, cloudwatch):
    calls = patch_probes(monkeypatch)

    assert canary.main() == 0

    assert metric_values(cloudwatch) == {"youtube": 1.0, "twitch": 1.0, "kick": 1.0}
    # Every probe runs the real 1s->6s extraction with the platform selector.
    assert [(c["start"], c["end"]) for c in calls] == [(1.0, 6.0)] * 3
    assert [c["platform"] for c in calls] == ["youtube", "twitch", "kick"]


def test_youtube_non_bot_failure_is_nonzero_exit(monkeypatch, cloudwatch):
    patch_probes(
        monkeypatch,
        failures={"youtube": ClipExtractionError("Clip extraction failed, will retry")},
    )

    assert canary.main() == 1

    assert metric_values(cloudwatch) == {"youtube": 0.0, "twitch": 1.0, "kick": 1.0}


def test_youtube_bot_check_is_tolerated(monkeypatch, cloudwatch):
    """A bot challenge means the egress IP is being challenged — an
    environment condition, not extractor breakage. Metric records the
    failure; exit code stays 0."""
    patch_probes(
        monkeypatch,
        failures={
            "youtube": ClipExtractionError(
                "Clip extraction failed, will retry",
                stderr_tail="ERROR: [youtube] x: Sign in to confirm you're not a bot.",
            )
        },
    )

    assert canary.main() == 0
    assert metric_values(cloudwatch)["youtube"] == 0.0


@pytest.mark.parametrize("platform", ["twitch", "kick"])
def test_twitch_and_kick_failures_never_fail_the_run(monkeypatch, cloudwatch, platform):
    patch_probes(monkeypatch, failures={platform: RuntimeError("extractor broke")})

    assert canary.main() == 0
    assert metric_values(cloudwatch)[platform] == 0.0


def test_metadata_failure_counts_as_probe_failure(monkeypatch, cloudwatch):
    patch_probes(monkeypatch)

    def broken_fetch(url, timeout=None):
        if "twitch" in url:
            raise RuntimeError("metadata exploded")
        return {"id": "x", "duration": 19.0}

    monkeypatch.setattr(canary, "fetch_metadata", broken_fetch)

    assert canary.main() == 0
    assert metric_values(cloudwatch)["twitch"] == 0.0


def test_env_var_overrides_probe_url(monkeypatch, cloudwatch):
    calls = patch_probes(monkeypatch)
    monkeypatch.setenv("CANARY_URL_YOUTUBE", "https://www.youtube.com/watch?v=override")

    canary.main()

    youtube_call = next(c for c in calls if c["platform"] == "youtube")
    assert youtube_call["url"] == "https://www.youtube.com/watch?v=override"


def test_cloudwatch_failure_does_not_crash_the_canary(monkeypatch):
    patch_probes(monkeypatch)

    class BrokenCloudWatch:
        def put_metric_data(self, **kwargs):
            raise RuntimeError("cloudwatch down")

    monkeypatch.setattr(canary.boto3, "client", lambda *a, **k: BrokenCloudWatch())

    assert canary.main() == 0  # probes succeeded; metrics are best-effort


def test_default_urls_match_ci_canary():
    """The prod canary must probe the same targets as the CI canary
    (.github/workflows/canary.yml)."""
    assert canary.DEFAULT_URLS == {
        "youtube": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
        "twitch": "https://www.twitch.tv/videos/2517956781",
        "kick": "https://kick.com/xqc/videos/62085598-8a11-424e-a827-171a0c8db6ae",
    }
