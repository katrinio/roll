#!/usr/bin/env bash
# Restores a snapshot made by scripts/backup.sh. The current data is moved aside, never deleted.
# Usage: scripts/restore.sh /srv/backups/roll/<stamp>
set -euo pipefail
cd "$(dirname "$0")/.."

snapshot="${1:?Usage: scripts/restore.sh <snapshot folder>}"
data="${ROLL_DATA:-/srv/data/roll}"
if [[ "$(sqlite3 "$snapshot/roll.db" 'PRAGMA integrity_check;')" != "ok" ]]; then
  echo "ERROR: $snapshot/roll.db is missing or damaged" >&2
  exit 1
fi

aside="$data.before-restore-$(date -u +%Y%m%dT%H%M%SZ)"
docker compose stop roll
mv "$data" "$aside"
mkdir -p "$data/.roll/sheets"
cp "$snapshot/roll.db" "$data/.roll/roll.db"
find "$snapshot/sheets" -maxdepth 1 -type f -name '*.jpg' -exec cp -p {} "$data/.roll/sheets/" \;
docker compose start roll
scripts/healthcheck.sh
echo "Restored $snapshot. The previous data is in $aside"
