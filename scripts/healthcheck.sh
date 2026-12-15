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
docker compose logs --tail=50 roll
exit 1
