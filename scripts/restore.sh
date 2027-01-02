#!/usr/bin/env bash
# Restores a snapshot made by scripts/backup.sh. The current data is moved aside, never deleted.
# Usage: scripts/restore.sh /srv/backups/roll/<stamp>
set -euo pipefail
umask 077 # auth.db names people: only the owner may read the restored data
cd "$(dirname "$0")/.."
# shellcheck source=scripts/secrets.sh
source scripts/secrets.sh

snapshot="${1:?Usage: scripts/restore.sh <snapshot folder>}"
data="${ROLL_DATA:-/srv/data/roll}"
data="${data%/}"
# The version that runs after the restore: the deployed one, or the one deploy.sh rolls back to.
ROLL_TAG="${ROLL_TAG:-$(cat .roll-current 2>/dev/null || echo local)}"
export ROLL_TAG

found=0
for db in "$snapshot/auth.db" "$snapshot/roll.db" "$snapshot"/users/*/roll.db; do
  if [[ -f "$db" ]]; then
    found=1
    if [[ "$(sqlite3 "$db" 'PRAGMA integrity_check;')" != "ok" ]]; then
      echo "ERROR: $db is damaged" >&2
      exit 1
    fi
  fi
done
if [[ "$found" == 0 ]]; then
  echo "ERROR: $snapshot holds no database" >&2
  exit 1
fi

# Without the secrets Roll could not start after the restore.
read_secrets || { echo "ERROR: the secrets could not be read from Infisical. Nothing was changed" >&2; exit 1; }
missing="$(missing_secrets "$(<compose.yml)")"
if [[ -n "$missing" ]]; then
  echo "ERROR: Infisical has no value for $missing. Nothing was changed" >&2
  exit 1
fi

# Copies the snapshot catalog $1 (roll.db, sheets/) into the folder $2.
restore_catalog() {
  mkdir -p "$2/.roll/sheets"
  cp "$1/roll.db" "$2/.roll/roll.db"
  if [[ -d "$1/sheets" ]]; then
    find "$1/sheets" -maxdepth 1 -type f -name '*.jpg' -exec cp -p {} "$2/.roll/sheets/" \;
  fi
}

# The sessions of the snapshot end before anything is touched: a failure here changes nothing.
if [[ -f "$snapshot/auth.db" ]]; then
  accounts="$(mktemp "$data.auth-XXXXXX")"
  trap 'rm -f "$accounts"' EXIT
  cp "$snapshot/auth.db" "$accounts"
  scripts/revoke-sessions.sh "$accounts"
fi

aside="$data.before-restore-$(date -u +%Y%m%dT%H%M%SZ)"
# The folder is missing when it was lost, or after an interrupted restore.
[[ ! -d "$data" ]] || chmod 700 "$data" # it keeps this mode when it is set aside
docker compose stop roll
if [[ -d "$data" ]]; then
  mv "$data" "$aside"
else
  aside="nowhere: $data was missing"
fi
mkdir -p "$data"
if [[ -f "$snapshot/auth.db" ]]; then
  mv "$accounts" "$data/auth.db"
fi
if [[ -f "$snapshot/roll.db" ]]; then
  restore_catalog "$snapshot" "$data"
fi
for user in "$snapshot"/users/*/; do
  if [[ -f "${user}roll.db" ]]; then
    restore_catalog "${user%/}" "$data/users/$(basename "$user")"
  fi
done
docker compose up -d --no-build roll
scripts/healthcheck.sh
echo "Restored $snapshot. The previous data is in $aside"
