# Deploying schema 6

A checklist for the release that upgrades every catalog from schema 5 to 6: ISO ranges and EI. Use it once, then delete this file. How deployment works in general: [deployment.md](deployment.md).

**The step is one-way.** v0.31.0 cannot open an upgraded catalog. Going back means restoring a snapshot, and everything written after it is lost. So nothing may write from the snapshot until the check has passed.

- **Merging the release into `main` deploys it**, about five minutes later and without another question. Stop all writers before the merge.
- `deploy.sh` takes its own snapshot while the old version still serves, and the site is open again as soon as `/health` answers. Neither leaves time for a check.
- **Only for a release without [#72](https://github.com/katrinio/roll/pull/72)** (sessions on the server). It changes `auth.db` too, and then almost every GET writes. The check refuses such a release. If #72 must be in it, rewrite this checklist first.
- Run the commands on the VPS as `katrin`, in one `bash` session, in `/home/katrin/projects/roll`. They print counts only, no data of users.

## The check

Paste this function first. It compares two snapshots of `backup.sh`, before and after the upgrade, and changes nothing.

```bash
check() ( # check <snapshot before> <snapshot after> [schema after: 6, or 5 for "nothing changed"]
  set -euo pipefail
  before="$1" after="$2" expected="${3:-6}" bad=0 catalogs=0
  note() { echo "BAD  $*"; bad=1; }
  ask() { sqlite3 -init /dev/null -readonly "$@"; }
  rows() { ask "$1" "SELECT $3 FROM \"$2\" ORDER BY $3;"; } # every row, repeated ones too
  schema() { # every table, index, trigger and view, without spaces; $2 and $3: the text of films and rolls
    ask "$1" "WITH s AS (SELECT type, name, tbl_name, replace(replace(coalesce(sql, ''), char(10), ''), ' ', '') AS sql FROM sqlite_master)
      SELECT type, name, tbl_name, CASE WHEN type = 'table' AND name = 'films' THEN ${2:-sql}
        WHEN type = 'table' AND name = 'rolls' THEN ${3:-sql} ELSE sql END FROM s ORDER BY 1, 2;"
  }
  compare() { # compare <old db> <new db> <name> <schema before> <schema after>
    local t c a b films="" rolls="" columns old new
    [[ "$(ask "$1" 'PRAGMA user_version;') $(ask "$2" 'PRAGMA user_version;')" == "$4 $5" ]] || { note "$3: schema is not $4 before and $5 after"; return 0; }
    [[ "$(ask "$2" 'PRAGMA integrity_check;')" == ok ]] || note "$3: integrity"
    [[ -z "$(ask "$2" 'PRAGMA foreign_key_check;')" ]] || note "$3: foreign keys"
    if [[ "$4 $5" == "5 6" ]]; then # the only changes of the schema that are expected
      films="substr(replace(sql, ',isoINTEGERCHECK(iso>0)', ''), 1, length(replace(sql, ',isoINTEGERCHECK(iso>0)', '')) - 1)
        || ',iso_minINTEGERCHECK(iso_min>0),iso_maxINTEGERCHECK((iso_minISNULL)=(iso_maxISNULL)AND(iso_minISNULLORiso_min<=iso_max)))'"
      rolls="substr(sql, 1, length(sql) - 1) || ',exposure_indexINTEGERCHECK(exposure_index>0))'"
    fi
    a="$(schema "$1" "$films" "$rolls")" b="$(schema "$2")"
    [[ -n "$a" && "$a" == "$b" ]] || note "$3: tables, columns, indexes or constraints are not the expected ones"
    while read -r t; do
      columns="$(ask "$1" "SELECT name FROM pragma_table_info('$t') ORDER BY cid;")" old="" new=""
      for c in $columns; do
        if [[ "$4 $5 $t $c" == "5 6 films iso" ]]; then # one ISO became two equal bounds
          old+=",quote(iso),quote(iso)" new+=",quote(iso_min),quote(iso_max)"
        else
          old+=",quote(\"$c\")" new+=",quote(\"$c\")"
        fi
      done
      [[ "$4 $5 $t" != "5 6 rolls" ]] || { old+=",'NULL'" new+=",quote(exposure_index)"; } # no EI yet
      a="$(rows "$1" "$t" "${old#,}" 2>/dev/null; echo "$?")" b="$(rows "$2" "$t" "${new#,}" 2>/dev/null; echo "$?")"
      [[ "${a##*$'\n'}" == 0 && "$a" == "$b" ]] || note "$3: rows of $t"
    done < <(ask "$1" "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name;")
  }
  accounts="$(ask "$before/auth.db" 'PRAGMA user_version;')"
  compare "$before/auth.db" "$after/auth.db" accounts "$accounts" "$accounts"
  for old in "$before"/users/*/; do
    catalogs=$((catalogs + 1)) name="catalog $catalogs" new="$after/users/$(basename "$old")/"
    [[ -f "${old}roll.db" && -f "${new}roll.db" ]] || { note "$name: missing"; continue; }
    compare "${old}roll.db" "${new}roll.db" "$name" 5 "$expected"
    diff -rq "${old}sheets" "${new}sheets" >/dev/null || note "$name: contact sheets"
    echo "$name: $(ask "${new}roll.db" "SELECT (SELECT count(*) FROM rolls) || ' rolls, ' || (SELECT coalesce(sum(quantity), 0) FROM stock) || ' films in stock';")"
  done
  for new in "$after"/users/*/; do
    [[ -d "$before/users/$(basename "$new")" ]] || note "a new catalog"
  done
  [[ "$bad" == 0 && "$catalogs" -gt 0 ]] && echo "CHECK PASSED: $catalogs catalogs, schema 5 before and $expected after"
)
```

It compares:

- **The schema.** The same tables, indexes and constraints, with the same text. The only changes allowed from 5 to 6: `films.iso` is replaced by `iso_min` and `iso_max` with their constraints, and `rolls` gets `exposure_index`.
- **The rows.** Every value with its type, and how often each row occurs. Both bounds must equal the old ISO, and every EI must be empty.
- **The accounts**, where nothing may change, and the bytes of the contact sheets.

Only the line `CHECK PASSED` means success. One `BAD` can be harmless: `a new catalog` appears when a signed-in user without one opens the site.

## 1. Rehearse on a copy

Any day before the release, after the change is in `next`. Users notice nothing.

- [ ] The release does not change `auth.db`. This must print nothing:

  ```bash
  git fetch --quiet origin && git diff --stat v0.31.0 origin/next -- src/roll/app/workspace/accounts.py src/roll/app/workspace/accounts_schema
  ```

- [ ] The running version is v0.31.0 and healthy. Write down the commit: it is the way back.

  ```bash
  cat .roll-current; git describe --tags "$(cat .roll-current)"; scripts/healthcheck.sh && echo healthy
  docker image inspect --format '{{.Id}}' "roll:$(cat .roll-current)"
  ```

- [ ] There is room for three more copies of the data: `du -sh /srv/data/roll; df -h /srv`.
- [ ] Take a snapshot and copy it off the server. `backup.sh` checks the integrity of each database and stops at a damaged one.

  ```bash
  snap="$(scripts/backup.sh)"; echo "$snap"
  ```

  On your computer: `rsync -a the-hub:/srv/backups/roll/ ~/roll-backups/`.
- [ ] Upgrade a copy with the new version, without a network, and check it. `sha` is the commit to be released.

  ```bash
  git fetch --quiet origin && sha="$(git rev-parse origin/next)"
  copy="$(mktemp -d /srv/backups/.roll-rehearsal.XXXXXX)" # not in /srv/backups/roll: that whole folder goes to the off-site storage
  image="roll-rehearsal:${copy##*.}" # its own name, so that two rehearsals cannot meet
  git archive "$sha" | docker build --quiet -t "$image" -
  cp "$snap/auth.db" "$copy/"
  for user in "$snap"/users/*/; do
    mkdir -p "$copy/users/$(basename "$user")/.roll/sheets"
    cp "$user/roll.db" "$copy/users/$(basename "$user")/.roll/"
    cp -R "$user/sheets/." "$copy/users/$(basename "$user")/.roll/sheets/"
  done
  time docker run --rm --network none --user "$(id -u):$(id -g)" -v "$copy:/data" "$image" \
    python -c 'from pathlib import Path; from roll.app.workspace import db; [db.connect(path.parents[1]).close() for path in Path("/data/users").glob("*/.roll/roll.db")]'
  check "$snap" "$(ROLL_DATA="$copy" ROLL_BACKUPS="$copy/after" scripts/backup.sh)"
  ```

- [ ] `CHECK PASSED`. Then delete the copy, it holds data of users: `rm -rf "${copy:?}"; docker image rm "${image:?}"`.

**Stop here** if anything says `BAD`. Production was not touched.

## 2. Stop every writer

Choose a quiet hour. Roll does not answer for about ten minutes, pages say "We're updating Roll", and Uptime Kuma may report it. After the deployment pages can be read, and writes stay closed until the check has passed.

What can change the data, and what stops it:

| Writer | What it writes | Stopped by |
|---|---|---|
| `POST /api/*`, `/logout` | catalogs, contact sheets, the consent in `auth.db` | nginx, then the stopped container |
| `GET /auth/telegram/callback` | users, used invitations, the first catalog | nginx, then the stopped container |
| Any GET of a signed-in user | an empty catalog if the user has none; the owner's old catalog moves into the owner's folder | the stopped container. Later the check reports it |
| Admin API, called by cockpit over the network `hub` | approvals, disabling, registration mode, invitations | stopping cockpit until the check has passed. nginx does not see these requests |
| A request whose browser is gone | it still finishes its write | a stop that waits for it |
| Start of `rl serve` | upgrades, finishes or removes interrupted contact sheets | expected only in the deployment |
| `rl`, `sqlite3`, `restore.sh` by hand, another deployment | anything | you. The proof below finds an open file |

Nothing else runs in the background: analytics only sends, and the daily backup only reads.

- [ ] The planned maintenance of the server is over, and the check that every service came back has passed.
- [ ] No deployment of Roll or cockpit is running or waiting in **Actions**, and nobody else works on the server.
- [ ] Refuse writes in nginx. This also holds after the deployment.

  ```bash
  site=/etc/nginx/sites-available/roll.finpipe.net   # without .conf, unlike the file in the-hub-infra
  if [[ ! -f "$site" ]] || ! grep -q 'server_name roll.finpipe.net;' "$site"; then
    echo "STOP: $site is not the site of Roll. Nothing was changed."
  elif grep -q roll-read-only "$site"; then # a second copy would replace the open version, and step 4 would not open writes
    echo "STOP: writes are closed already. Nothing was changed."
  else
    sudo cp "$site" /root/roll.nginx.before &&
    printf '%s\n' 'if ($request_method !~ ^(GET|HEAD)$) { return 503; }' 'if ($uri ~ ^/(auth|invite)/) { return 503; }' |
      sudo tee /etc/nginx/snippets/roll-read-only.conf >/dev/null &&
    sudo sed -i '/server_name roll.finpipe.net;/a include snippets/roll-read-only.conf;' "$site" &&
    sudo nginx -t && sudo systemctl reload nginx
  fi
  ```

  After `STOP` or an error, do not go on until you know why.

- [ ] Prove it. The answers must be `503`, `503` and `200`.

  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' -X POST https://roll.finpipe.net/api/stock
  curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/auth/telegram
  curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/health
  ```

- [ ] Stop cockpit. Postbox and Look at Me cannot be managed from it meanwhile. The second command must print nothing.

  ```bash
  docker stop $(docker ps -q --filter label=com.katrin.logs.app=cockpit)
  docker ps --filter label=com.katrin.logs.app=cockpit --format '{{.Names}}'
  ```

  Do not disconnect Roll from the network `hub` instead: its port can stop answering, and the site goes down.
- [ ] Stop Roll. It takes no new requests and finishes the running ones, so the command returns when the last write is done.

  ```bash
  for slot in {0..17}; do touch "/run/hub-maintenance/roll.$(($(date +%s) / 100 + slot))"; done
  docker compose stop -t 300 roll
  docker inspect --format '{{.State.Running}} {{.State.ExitCode}}' roll
  ```

  The answer must be `false 0`. `137` means that Roll was killed in the middle of something: `docker compose start roll`, which repairs it, wait for `scripts/healthcheck.sh` and stop it again.
- [ ] Prove that nothing writes: no container has the data, no process has a file of it open, no write is half done.

  ```bash
  quiet() ( # quiet <data>
    set -euo pipefail
    data="$(realpath "$1")" found=""
    # Without these answers the proof would be empty, not good.
    [[ -f "$data/auth.db" ]] && docker ps -q >/dev/null && sudo test -d /proc/1/fd || { echo "NOT QUIET: cannot check"; exit 1; }
    while read -r name source; do # also a container that has a parent folder
      [[ "$source/" != "$data/"* && "$data/" != "${source%/}/"* ]] || found+="container $name"$'\n'
    done < <(docker ps -q | xargs -r docker inspect --format '{{$n := .Name}}{{range .Mounts}}{{if .RW}}{{println $n .Source}}{{end}}{{end}}' | grep .)
    found+="$(sudo find /proc/[0-9]*/fd -lname "$data/*" 2>/dev/null || true)"$'\n'
    found+="$(find "$data" \( -name '*-wal' -size +0 \) -o -name '*-journal' -o -name '*.jpg.new' -o -name '*.deleting' -o -name '.*.part')"
    [[ -z "${found//$'\n'/}" ]] && echo "QUIET" || { echo "NOT QUIET"; echo "$found" | sed "s#$data/users/[^/]*#<user>#"; exit 1; }
  )
  state() { find "$1" -type f ! -name '*-shm' ! -name '*-wal' -exec sha256sum {} + | sort | sha256sum; }
  quiet /srv/data/roll
  ```

  `NOT QUIET` with a process: wait for it or end it, and ask again. With a file: start Roll, stop it again, and ask again. Do not go on without `QUIET`.
- [ ] Take **the** snapshot, the one to go back to. The data must be the same before and after it.

  ```bash
  first="$(state /srv/data/roll)"; snap="$(scripts/backup.sh)"; echo "$snap"
  quiet /srv/data/roll && [[ "$first" == "$(state /srv/data/roll)" ]] && echo "SNAPSHOT IS FINAL"
  ```

- [ ] `SNAPSHOT IS FINAL`. Copy it off the server as in step 1. Leave Roll stopped.

## 3. Deploy and check

- [ ] Merge the release pull request `next` → `main` with a merge commit, and watch **↗️ Release** until it ends with `deployed: OK`.
- [ ] Nothing was written between the snapshot and the upgrade: the snapshot that `deploy.sh` took holds the same data.

  ```bash
  deployed="$(ls -d /srv/backups/roll/20* | tail -1)"
  [[ "$deployed" != "$snap" ]] && check "$snap" "$deployed" 5
  ```

- [ ] The upgrade changed only what it should.

  ```bash
  check "$snap" "$(scripts/backup.sh)"
  ```

- [ ] One `Database upgraded` per catalog, from 5 to 6, and no errors.

  ```bash
  docker compose logs --no-log-prefix roll | grep -c '"Database upgraded"'
  docker compose logs --no-log-prefix roll | grep -E '"level": "(ERROR|CRITICAL)"'
  ```

- [ ] Look at the Archive, the Fridge and a roll in the browser. Nothing has an EI yet.

**Go** only with `CHECK PASSED` twice, no errors and pages that look right. Otherwise [restore](#5-go-back) while writes are still closed: nothing is lost then.

## 4. Open writes

- [ ] Bring back cockpit and the site. The answer must no longer be 503.

  ```bash
  docker start $(docker ps -aq --filter label=com.katrin.logs.app=cockpit)
  sudo cp /root/roll.nginx.before "$site" && sudo rm /etc/nginx/snippets/roll-read-only.conf
  sudo nginx -t && sudo systemctl reload nginx
  curl -s -o /dev/null -w '%{http_code}\n' -X POST https://roll.finpipe.net/api/stock
  ```

- [ ] In your own catalog set an EI on a roll, reload, and clear it.
- [ ] Look at the errors in the log again after an hour and the next day. Keep the snapshot until then: snapshots live 30 days.

## 5. Go back

| What happened | What to do | What is lost |
|---|---|---|
| The tests, the release or the build fail, Roll is still stopped | `docker compose start roll`, check `scripts/healthcheck.sh`, then open writes. | nothing |
| The new version does not answer `/health` | Nothing: `deploy.sh` restores its own snapshot and starts v0.31.0. Check that `cat .roll-current` is the commit from step 1, then open writes. | nothing |
| `BAD`, errors or wrong pages, writes still closed | Restore as below, then open writes. | nothing |
| A problem after writes were opened | Prefer a fix in a new release. Restore only if data is being damaged: close writes first. | everything written since the snapshot; it stays in the folder set aside |

Do not use `deploy.sh` with the old version, or **🚀 Deploy**: v0.31.0 refuses the upgraded catalogs, and the script starts the new version again. `restore.sh` alone starts the new version too, which upgrades the snapshot again. Give it the old one:

```bash
old="$(cat .roll-previous)"   # must be the commit from step 1
docker image inspect --format '{{.Id}}' "roll:$old" &&
  git checkout --quiet --detach "$old" &&
  ROLL_TAG="$old" scripts/restore.sh "$snap" &&
  echo "$old" > .roll-current &&
  for db in /srv/data/roll/users/*/.roll/roll.db; do sqlite3 "$db" 'PRAGMA user_version;'; done
```

- [ ] It prints `5` for every catalog. The upgraded data is in `/srv/data/roll.before-restore-<time>`: keep it until the cause is known.
- [ ] Open writes, [step 4](#4-open-writes), without the EI.
- [ ] Release nothing until the fix is in `main`: every release deploys the new schema again.

One user's catalog can also go back to its own copy, `.roll/backups/roll-<time>-v5.db`, but only together with v0.31.0 for everyone.
