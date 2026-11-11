#!/usr/bin/env bash
# Dump the database to backups/vidclipper-<timestamp>.sql.gz and keep the
# newest $BACKUP_KEEP dumps (default 14). The database holds your clip list,
# schedules and platform tokens; clip files are not included (they can be
# re-made). Copy backups/ off the server too (docs/VPS-SETUP.md).
#
#   deploy/backup.sh
#   BACKUP_KEEP=30 deploy/backup.sh
set -euo pipefail

cd "$(dirname "$0")/.."
keep="${BACKUP_KEEP:-14}"
mkdir -p backups
chmod 700 backups

file="backups/vidclipper-$(date +%Y%m%d-%H%M%S).sql.gz"
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres \
  pg_dump --clean --if-exists -U vidclipper vidclipper | gzip > "$file.partial"
mv "$file.partial" "$file"
chmod 600 "$file"
echo "Saved $file ($(du -h "$file" | cut -f1))"

# Newest first; delete everything after the first $keep.
ls -1t backups/vidclipper-*.sql.gz | tail -n +"$((keep + 1))" | xargs -r rm --
