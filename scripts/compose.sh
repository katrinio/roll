#!/usr/bin/env bash
# docker compose with the secrets of rl serve, see scripts/secrets.sh.
# Usage: scripts/compose.sh up -d roll
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/secrets.sh
source scripts/secrets.sh
read_secrets || { echo "ERROR: the secrets could not be read from Infisical" >&2; exit 1; }
exec docker compose "$@"
