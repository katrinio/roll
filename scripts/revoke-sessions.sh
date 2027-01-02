#!/usr/bin/env bash
# Ends every session in a copy of auth.db. A backup holds sessions that were ended after it was made:
# run this on a restored copy before Roll starts. It can be run twice.
# Usage: scripts/revoke-sessions.sh <auth.db>
set -euo pipefail

db="${1:?Usage: scripts/revoke-sessions.sh <auth.db>}"
if [[ ! -f "$db" ]]; then # sqlite3 would create it
  echo "ERROR: $db is missing" >&2
  exit 1
fi
count=0
# Versions of auth.db before 3 have no sessions. Without -init a ~/.sqliterc could change the output.
table="$(sqlite3 -init /dev/null "$db" "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'sessions';")"
if [[ "$table" == 1 ]]; then
  count="$(sqlite3 -init /dev/null -bail "$db" 'DELETE FROM sessions; SELECT changes();')"
fi
echo "Sessions ended: $count"
