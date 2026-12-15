#!/usr/bin/env bash
# A consistent snapshot of the Roll catalog: the database first, then the contact sheets.
# Every roll in the database copy finds its sheet; a sheet added in between is only extra.
# Usage: scripts/backup.sh   prints the snapshot folder
set -euo pipefail

data="${ROLL_DATA:-/srv/data/roll}"
backups="${ROLL_BACKUPS:-/srv/backups/roll}"
keep_days="${ROLL_BACKUP_DAYS:-30}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
partial="$backups/.$stamp.partial"

mkdir -p "$partial/sheets"
trap 'rm -rf "$partial"' EXIT
sqlite3 "$data/.roll/roll.db" ".backup '$partial/roll.db'"
# A single file: the copy keeps no -wal or -shm next to it.
sqlite3 "$partial/roll.db" 'PRAGMA journal_mode = DELETE;' >/dev/null
rm -f "$partial/roll.db-wal" "$partial/roll.db-shm" # stale after the switch (macOS keeps them)
if [[ "$(sqlite3 "$partial/roll.db" 'PRAGMA integrity_check;')" != "ok" ]]; then
  echo "ERROR: integrity check failed for $partial/roll.db" >&2
  exit 1
fi
# Sheets are never changed in place, only replaced by rename, so a hard link keeps
# this version and costs no space while the sheet stays the same.
if [[ -d "$data/.roll/sheets" ]]; then
  find "$data/.roll/sheets" -maxdepth 1 -type f -name '*.jpg' -exec ln {} "$partial/sheets/" \;
fi
mv "$partial" "$backups/$stamp"
trap - EXIT
find "$backups" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$keep_days" -exec rm -rf {} +
echo "$backups/$stamp"
