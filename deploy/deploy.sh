#!/usr/bin/env bash
# Build and (re)start VidClipper on the VPS. Safe to run repeatedly: database
# migrations run automatically when the API starts.
#
#   deploy/deploy.sh            pull the latest code, then rebuild and restart
#   deploy/deploy.sh --no-pull  rebuild and restart the code already here
set -euo pipefail

cd "$(dirname "$0")/.."

compose() { docker compose -f docker-compose.yml -f docker-compose.prod.yml "$@"; }

if [[ ! -f .env ]]; then
  echo "Missing .env. Create it from the template first:" >&2
  echo "  cp deploy/env.example .env && nano .env" >&2
  exit 1
fi

if [[ "${1:-}" != "--no-pull" ]]; then
  echo "==> Pulling the latest code"
  git pull --ff-only
fi

echo "==> Building and starting containers"
compose up -d --build --remove-orphans

echo "==> Waiting for the app to answer on 127.0.0.1:8080"
for _ in $(seq 1 60); do
  # Quiet: 502s are expected while containers restart.
  if curl -fs -o /dev/null http://127.0.0.1:8080/healthz \
    && curl -fs -o /dev/null http://127.0.0.1:8080/; then
    compose ps
    echo
    echo "VidClipper is up. Open ${PUBLIC_URL:-$(grep -E '^PUBLIC_URL=' .env | cut -d= -f2-)}"
    docker image prune -f >/dev/null
    exit 0
  fi
  sleep 3
done

echo "The app did not come up within 3 minutes. Recent logs:" >&2
compose logs --tail 60 >&2
exit 1
