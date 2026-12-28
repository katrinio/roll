#!/usr/bin/env bash
# docker compose with the secrets of rl serve from Infisical prod /roll.
# Usage: scripts/compose.sh up -d roll
# The machine identity is in ~/.config/infisical/roll-auth.env (INFISICAL_CLIENT_ID,
# INFISICAL_CLIENT_SECRET, INFISICAL_PROJECT_ID).
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=/dev/null
source "${INFISICAL_AUTH_FILE:-$HOME/.config/infisical/roll-auth.env}"
INFISICAL_TOKEN="$(infisical login --method=universal-auth --client-id="$INFISICAL_CLIENT_ID" \
  --client-secret="$INFISICAL_CLIENT_SECRET" --silent --plain)"
export INFISICAL_TOKEN
project="$INFISICAL_PROJECT_ID"
unset INFISICAL_CLIENT_ID INFISICAL_CLIENT_SECRET INFISICAL_PROJECT_ID
exec infisical run --projectId="$project" --env=prod --path=/roll --silent -- docker compose "$@"
