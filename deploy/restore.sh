#!/usr/bin/env bash
# Restore a dump made by deploy/backup.sh, replacing the current database.
#
#   deploy/restore.sh backups/vidclipper-20261111-030000.sql.gz
set -euo pipefail

cd "$(dirname "$0")/.."
dump="${1:?usage: deploy/restore.sh backups/<file>.sql.gz}"
[[ -f "$dump" ]] || { echo "No such file: $dump" >&2; exit 1; }

compose() { docker compose -f docker-compose.yml -f docker-compose.prod.yml "$@"; }

read -r -p "Replace the current database with $dump? [y/N] " answer
[[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Aborted."; exit 1; }

# Stop the writers so nothing changes mid-restore.
compose stop api worker
gunzip -c "$dump" | compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U vidclipper vidclipper
compose start api worker
for _ in $(seq 1 40); do
  curl -fs -o /dev/null http://127.0.0.1:8080/healthz && break
  sleep 2
done
echo "Restored $dump"
