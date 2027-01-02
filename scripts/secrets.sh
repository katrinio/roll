# shellcheck shell=bash
# The secrets of rl serve from Infisical prod /roll. compose.sh, deploy.sh and restore.sh source this file.
# They stay in the environment of the script: never on disk, never printed, never an argument.
# The machine identity is in ~/.config/infisical/roll-auth.env (INFISICAL_CLIENT_ID,
# INFISICAL_CLIENT_SECRET, INFISICAL_PROJECT_ID).

infisical_env() {
  # shellcheck source=/dev/null
  source "${INFISICAL_AUTH_FILE:-$HOME/.config/infisical/roll-auth.env}" &&
    INFISICAL_TOKEN="$(infisical login --method=universal-auth --client-id="$INFISICAL_CLIENT_ID" \
      --client-secret="$INFISICAL_CLIENT_SECRET" --silent --plain)" &&
    export INFISICAL_TOKEN &&
    infisical run --projectId="$INFISICAL_PROJECT_ID" --env=prod --path=/roll --silent \
      -- env -0 ROLL_SECRETS_READ=1
}

# Exports every ROLL_* variable. A script started from this one finds them and does not ask again,
# so Infisical may fail from here on.
read_secrets() {
  local pair
  [[ -z "${ROLL_SECRETS_READ:-}" ]] || return 0
  while IFS= read -r -d '' pair; do
    # bash prints the value of a name that it cannot export.
    [[ ! "$pair" =~ ^ROLL_[A-Z0-9_]+= ]] || export "${pair?}"
  done < <(infisical_env)
  # The mark comes last. Without it Infisical has failed: the status of <() is lost.
  [[ -n "${ROLL_SECRETS_READ:-}" ]]
}

# The names rl serve refuses to start without and that have no value. $1 is the text of compose.yml,
# which tells the versions apart: up to 0.32 it has ROLL_SECRET.
missing_secrets() {
  local name missing=""
  for name in ROLL_TELEGRAM_CLIENT_ID ROLL_TELEGRAM_CLIENT_SECRET ROLL_SECRET; do
    if [[ "$1" == *"{$name:"* && "${!name:-}" != *[![:space:]]* ]]; then
      missing+=" $name"
    fi
  done
  echo "${missing# }"
}
