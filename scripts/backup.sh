#!/usr/bin/env bash
# A consistent snapshot of Roll: auth.db, then every catalog, each database before its sheets.
# Every roll in a database copy finds its sheet; a sheet added in between is only extra.
# Layout: auth.db, roll.db + sheets/ for the single catalog of earlier versions (the layout
# an older restore.sh reads), and users/<id>/roll.db + sheets/ for each user's catalog.
# Usage: scripts/backup.sh   prints the snapshot folder
set -euo pipefail
umask 077 # auth.db names people: only the owner may read a snapshot

data="${ROLL_DATA:-/srv/data/roll}"
backups="${ROLL_BACKUPS:-/srv/backups/roll}"
keep_days="${ROLL_BACKUP_DAYS:-30}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
partial="$backups/.$stamp.partial"

# Copies a live database into one checked file.
copy_db() {
  sqlite3 "$1" ".backup '$2'"
  # A single file: the copy keeps no -wal or -shm next to it.
  sqlite3 "$2" 'PRAGMA journal_mode = DELETE;' >/dev/null
  rm -f "$2-wal" "$2-shm" # stale after the switch (macOS keeps them)
  if [[ "$(sqlite3 "$2" 'PRAGMA integrity_check;')" != "ok" ]]; then
    echo "ERROR: integrity check failed for $2" >&2
    exit 1
  fi
}

# Copies the catalog in folder $1 (with .roll/) into the snapshot folder $2.
copy_catalog() {
  mkdir -p "$2/sheets"
  copy_db "$1/.roll/roll.db" "$2/roll.db"
  # Sheets are never changed in place, only replaced by rename, so a hard link keeps
  # this version and costs no space while the sheet stays the same.
  if [[ -d "$1/.roll/sheets" ]]; then
    find "$1/.roll/sheets" -maxdepth 1 -type f -name '*.jpg' -exec ln {} "$2/sheets/" \;
  fi
}

mkdir -p "$partial"
trap 'rm -rf "$partial"' EXIT
if [[ -f "$data/auth.db" ]]; then
  copy_db "$data/auth.db" "$partial/auth.db"
fi
if [[ -f "$data/.roll/roll.db" ]]; then
  copy_catalog "$data" "$partial"
fi
for user in "$data"/users/*/; do
  if [[ -f "$user.roll/roll.db" ]]; then
    copy_catalog "${user%/}" "$partial/users/$(basename "$user")"
  fi
done
mv "$partial" "$backups/$stamp"
trap - EXIT
find "$backups" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$keep_days" -exec rm -rf {} +
# The logs that healthcheck.sh kept of versions that did not start.
failed="$(dirname "$0")/../.roll-failed"
if [[ -d "$failed" ]]; then
  find "$failed" -type f -name '*.log' -mtime +13 -delete
fi
echo "$backups/$stamp"
