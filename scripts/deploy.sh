#!/usr/bin/env bash
# Deploys a release tag or commit of Roll on the VPS: build, stop, snapshot, start, healthcheck.
# If the new version is not healthy, the version that ran before is started again.
# Usage:    scripts/deploy.sh <tag or commit>
# Rollback: scripts/deploy.sh "$(cat .roll-previous)"
# The GitHub Actions deploy key runs this script as its forced command, so the version
# then comes from SSH_ORIGINAL_COMMAND.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/secrets.sh
source scripts/secrets.sh

fail() {
  echo "::error::$1" >&2
  exit 1
}

# Until the exit nginx calls a Roll that does not answer planned work. Each file counts for its own
# 100 seconds, so after a killed deployment nginx stops believing them within 17 minutes.
# The contract is in hub-infra, nginx/snippets/unavailable.conf. A deployment works without it.
maintenance="${HUB_MAINTENANCE:-/run/hub-maintenance}"
# The old container, stopped for the snapshot, starts again if anything ends the script before the new one.
stopped=""
finish() {
  if [[ -n "$stopped" ]]; then
    docker compose start roll >/dev/null 2>&1 || echo "::error::Roll is stopped and did not start again." >&2
  fi
  rm -f "$maintenance"/roll.* 2>/dev/null || true
}
planned() {
  local now slot
  # Set here, so that a run refused earlier leaves the files of another deployment alone.
  trap finish EXIT
  now="$(($(date +%s) / 100))"
  for slot in {0..9}; do
    touch "$maintenance/roll.$((now + slot))" 2>/dev/null || {
      echo "::warning::The maintenance page could not be turned on. The deployment goes on without it."
      return 0
    }
  done
}

# Checks out and builds one version. The data folder is a volume and is never touched here.
# Chained with &&: the callers run it inside if, where set -e does not apply.
start() {
  git checkout --quiet --detach "$1" &&
    ROLL_VERSION="$(git describe --tags --abbrev=0 | sed 's/^v//')" &&
    ROLL_TAG="$(git rev-parse --short=12 HEAD)" &&
    export ROLL_VERSION ROLL_TAG &&
    docker compose config --quiet &&
    # Building is safe while the current container is still serving.
    docker compose build roll
}

# GitHub shows the output of a deployment to everyone, and the folder of a catalog is a user ID.
# Hides it in the errors of a script and of the programs it runs; the output stays as it is.
without_users() {
  { "$@" 2>&1 >&3 3>&- | sed -E 's#/users/[^/[:space:]]+#/users/<id>#g' >&2; } 3>&1
}

# The first deployment starts an empty catalog; later ones take a snapshot first.
prepare_data() {
  if [[ -e "$data" ]]; then
    # Nobody writes after the snapshot: a rollback that restores it would lose that.
    stopped=1 && docker compose stop roll &&
      snapshot="$(without_users scripts/backup.sh)" && echo "Snapshot: ${snapshot}"
  elif [[ -n "$previous" ]]; then
    # A catalog that vanished after a deployment is restored from a snapshot, not replaced.
    echo "::error::${data} is missing. Restore it with scripts/restore.sh." >&2
    return 1
  else
    echo "No catalog at ${data}: creating an empty one."
    mkdir -p "$data" && docker compose run --rm --no-deps roll rl init /data
  fi
}

# Not scripts/compose.sh: that of an earlier version asks Infisical again.
up() {
  stopped=""
  docker compose up -d roll
}

# The schema versions of all databases, to tell whether a failed version migrated any of them.
# Only for comparing: it has the user IDs.
schema() {
  local db versions=""
  for db in "$data/auth.db" "$data/.roll/roll.db" "$data"/users/*/.roll/roll.db; do
    if [[ -f "$db" ]]; then
      versions+="${db#"$data"/}=$(sqlite3 "$db" 'PRAGMA user_version;' 2>/dev/null || echo error) "
    fi
  done
  echo "${versions:-none}"
}

# git checkout replaces this file; bash has read the whole function by then.
main() {
  ref="${1:-${SSH_ORIGINAL_COMMAND:-}}"
  # A fixed version only: a release tag or a commit, never a branch or an option.
  [[ "$ref" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ || "$ref" =~ ^[0-9a-f]{7,40}$ ]] \
    || fail "Give a release tag (v1.2.3) or a commit SHA, not '${ref}'."
  previous="$(cat .roll-current 2>/dev/null || true)"
  data="${ROLL_DATA:-/srv/data/roll}"
  snapshot=""
  schema_before="$(schema)"

  git fetch --tags --quiet origin
  # The deploy key runs scripts/deploy.sh from this checkout, so it must stay in every version.
  git cat-file -e "${ref}^{commit}:scripts/deploy.sh" 2>/dev/null \
    || fail "${ref} is not a commit with scripts/deploy.sh, so it cannot be deployed here."

  # Before anything is stopped, and for both versions: the earlier one is the way back.
  read_secrets || fail "The secrets could not be read from Infisical. The running version was not changed."
  for version in "$ref" ${previous:+"$previous"}; do
    definition="$(git show "${version}:compose.yml")"
    missing="$(missing_secrets "$definition")"
    [[ -z "$missing" ]] \
      || fail "Infisical has no value for ${missing}, and ${version} needs it. The running version was not changed."
  done

  if ! { start "$ref" && echo "Deploying Roll ${ROLL_VERSION} (${ROLL_TAG}), running now: ${previous:-none}" \
    && planned && prepare_data; }; then
    [[ -z "$previous" ]] || git checkout --quiet --detach "$previous"
    fail "Roll ${ref} could not be built, or the snapshot or the new catalog failed. The running version was not changed."
  fi

  if ! { up && scripts/healthcheck.sh; }; then
    failed="$ROLL_TAG"
    if [[ -z "$previous" || "$previous" == "$failed" ]]; then
      fail "Roll ${failed} is not healthy and there is no previous version to start."
    fi
    echo "Roll ${failed} is not healthy. Starting ${previous} again." >&2
    docker compose stop roll || true # if it starts late, it must not take writes either
    planned # the time starts again for the rollback
    start "$previous" || fail "Roll ${failed} failed, and ${previous} could not be built again."
    # An older version cannot open a migrated catalog: it gets the snapshot taken before.
    if [[ -n "$snapshot" && "$(schema)" != "$schema_before" ]]; then
      echo "Roll ${failed} changed the schema. Restoring ${snapshot}." >&2
      without_users scripts/restore.sh "$snapshot" \
        || fail "Roll ${failed} failed, and restoring ${snapshot} for ${previous} failed too."
      fail "Roll ${failed} failed its healthcheck. Rolled back to ${previous} with the snapshot ${snapshot}; the data it replaced is kept in ${data}.before-restore-*."
    fi
    { up && scripts/healthcheck.sh; } \
      || fail "Roll ${failed} failed, and ${previous} did not start again either."
    fail "Roll ${failed} failed its healthcheck. Rolled back to ${previous}; no data was changed by the rollback."
  fi
  if [[ -n "$previous" && "$previous" != "$ROLL_TAG" ]]; then
    echo "$previous" > .roll-previous
  fi
  echo "$ROLL_TAG" > .roll-current
  docker compose ps
  echo "Roll ${ROLL_VERSION} (${ROLL_TAG}) deployed: OK"
}

main "$@"
exit
