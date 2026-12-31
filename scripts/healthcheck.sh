#!/usr/bin/env bash
# Waits until the Roll container answers /health through its published port.
set -euo pipefail
cd "$(dirname "$0")/.."

url="${ROLL_PUBLIC_URL:-https://roll.finpipe.net}"
host="${url#*://}"
for _attempt in {1..20}; do
  if curl --fail --silent -H "Host: ${host%%/*}" \
    "http://127.0.0.1:${ROLL_PORT:-8020}/health" >/dev/null; then
    exit 0
  fi
  sleep 3
done
docker compose ps
# Not printed: GitHub shows the output of a deployment to everyone. Saved before a rollback
# replaces the container and its log. scripts/backup.sh deletes old files.
umask 077
mkdir -p .roll-failed
chmod 700 .roll-failed # umask does not change a folder that is already there
failed=".roll-failed/$(date -u +%Y%m%dT%H%M%SZ)-${ROLL_TAG:-local}.log"
docker compose logs --no-color --no-log-prefix roll >"$failed" 2>&1 || true
chmod 600 .roll-failed/*.log
echo "Roll is not healthy. Its log on the server: $PWD/$failed"
exit 1
