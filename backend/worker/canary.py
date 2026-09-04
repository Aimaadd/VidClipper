"""Production extractor canary: `python -m worker.canary` (P2 prod-side half).

For each platform it runs the two real code paths users depend on —
app.ytdlp.fetch_metadata and worker.clipper.extract_clip (a 1s->6s section
into a temp dir) — and reports the result to CloudWatch:

    namespace  VidClipper/Canary
    metric     ProbeSuccess (1.0 success / 0.0 failure)
    dimension  Platform = youtube | twitch | kick

Scheduling (ECS scheduled task) and the alarm on the metric are Terraform's
job; the contract is exactly the command and metric shape above.

Probe URLs come from CANARY_URL_YOUTUBE / CANARY_URL_TWITCH / CANARY_URL_KICK
with the same defaults as the CI canary (.github/workflows/canary.yml).

Exit code: 0 always for twitch/kick failures (Kick VOD extraction is known-
broken upstream and Twitch is non-blocking too — the metric still records the
failure); nonzero only when YouTube fails with a NON-bot-check error. A
"Sign in to confirm" challenge means the egress IP is being bot-checked — an
environment condition, not extractor breakage — and is tolerated.
"""

import logging
import os
import sys
import tempfile
from pathlib import Path

import boto3

from app.config import get_settings
from app.ytdlp import fetch_metadata
from worker.clipper import extract_clip

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("worker.canary")

CANARY_NAMESPACE = "VidClipper/Canary"
CANARY_METRIC_NAME = "ProbeSuccess"

# Same targets as .github/workflows/canary.yml: "Me at the zoo" (never going
# away), a GamesDoneQuick Twitch highlight (highlights persist indefinitely),
# and a Kick VOD that rotates with retention (refresh periodically).
DEFAULT_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    "twitch": "https://www.twitch.tv/videos/2517956781",
    "kick": "https://kick.com/xqc/videos/62085598-8a11-424e-a827-171a0c8db6ae",
}

# Probe window: 5 seconds early in the video, same as the CI extraction probe.
PROBE_START_SECONDS = 1.0
PROBE_END_SECONDS = 6.0
METADATA_TIMEOUT_SECONDS = 60
EXTRACT_TIMEOUT_SECONDS = 300

# The YouTube bot-check classification borrowed from the CI canary: the
# runner/task IP being challenged is an environment condition, not extractor
# breakage, so it must not page anyone through the exit code.
BOT_CHECK_MARKER = "sign in to confirm"


def _is_bot_check(exc: BaseException) -> bool:
    haystack = f"{exc} {getattr(exc, 'stderr_tail', '')}".lower()
    return BOT_CHECK_MARKER in haystack


def probe_platform(platform: str, url: str) -> None:
    """Run the real metadata + extraction paths; raises on any failure."""
    meta = fetch_metadata(url, timeout=METADATA_TIMEOUT_SECONDS)
    if not meta.get("id") or not meta.get("duration"):
        raise RuntimeError(f"metadata incomplete for {platform}: {sorted(meta)[:5]}")
    with tempfile.TemporaryDirectory(prefix="vidclipper-canary-") as tmp:
        result = extract_clip(
            url,
            PROBE_START_SECONDS,
            PROBE_END_SECONDS,
            Path(tmp),
            timeout=EXTRACT_TIMEOUT_SECONDS,
            platform=platform,
        )
        logger.info(
            "canary %s ok: mode=%s bytes=%d", platform, result.mode, result.output_bytes
        )


def put_probe_metric(cloudwatch, platform: str, value: float) -> None:
    """Best-effort PutMetricData; a CloudWatch hiccup must not mask results."""
    try:
        cloudwatch.put_metric_data(
            Namespace=CANARY_NAMESPACE,
            MetricData=[
                {
                    "MetricName": CANARY_METRIC_NAME,
                    "Dimensions": [{"Name": "Platform", "Value": platform}],
                    "Value": value,
                }
            ],
        )
    except Exception:
        logger.exception("Failed to put canary metric for %s", platform)


def main() -> int:
    settings = get_settings()
    cloudwatch = boto3.client(
        "cloudwatch",
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    exit_code = 0
    for platform, default_url in DEFAULT_URLS.items():
        url = os.environ.get(f"CANARY_URL_{platform.upper()}", default_url)
        try:
            probe_platform(platform, url)
        except Exception as exc:
            bot_checked = _is_bot_check(exc)
            logger.error(
                "canary %s failed (bot_check=%s): %s", platform, bot_checked, exc
            )
            put_probe_metric(cloudwatch, platform, 0.0)
            # Only a real YouTube extractor failure fails the run: twitch is
            # non-blocking, kick is known-broken upstream, and a bot check is
            # an environment condition the metric already records.
            if platform == "youtube" and not bot_checked:
                exit_code = 1
            continue
        put_probe_metric(cloudwatch, platform, 1.0)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
