#!/usr/bin/env bash
# Can this server fetch from YouTube? Runs a metadata lookup and a real
# 3-second section download inside the worker, with the same settings as
# real clips (token helper, YTDLP_EXTRA_ARGS). Run it before relying on the
# server, and again if YouTube clips start failing.
#
#   deploy/check-youtube.sh [video-url]
set -euo pipefail

cd "$(dirname "$0")/.."
url="${1:-https://www.youtube.com/watch?v=jNQXAC9IVRw}"

docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T \
  -e CHECK_URL="$url" worker python - <<'PY'
import os
import sys
import tempfile
from pathlib import Path

from app.ytdlp import MetadataError, fetch_metadata
from worker.clipper import ClipExtractionError, extract_clip

url = os.environ["CHECK_URL"]
BOT_HINT = (
    "YouTube is bot-checking this server's IP. Set YTDLP_EXTRA_ARGS in .env to\n"
    "use your YouTube cookies or a residential proxy (docs/VPS-SETUP.md,\n"
    "'YouTube blocks the server'), run deploy/deploy.sh --no-pull, then\n"
    "run this check again."
)


def blocked(text: str) -> bool:
    return "confirm you" in text.lower() or "not a bot" in text.lower()


try:
    meta = fetch_metadata(url)
except MetadataError as exc:
    print(f"FAIL  metadata: {exc}")
    print(BOT_HINT)
    sys.exit(1)
print(f"OK    metadata: {meta.get('title')!r} ({meta.get('duration')} s)")

with tempfile.TemporaryDirectory() as tmp:
    try:
        result = extract_clip(url, 1.0, 4.0, Path(tmp), platform="youtube")
    except ClipExtractionError as exc:
        print(f"FAIL  download: {exc}")
        if blocked(exc.stderr_tail or ""):
            print(BOT_HINT)
        else:
            print((exc.stderr_tail or "")[-800:])
        sys.exit(1)
    print(f"OK    download: {result.output_bytes} bytes via {result.mode}")
print("YouTube works from this server.")
PY
