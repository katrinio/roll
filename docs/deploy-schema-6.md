# Deploying schema 6

A checklist for the release that upgrades every catalog from schema 5 to 6: ISO ranges and EI. Use it once, then delete this file. How deployment works in general: [deployment.md](deployment.md).

**The step is one-way.** v0.31.0 cannot open an upgraded catalog. Going back means restoring a snapshot, and everything written after it is lost. So users cannot write from before the snapshot until the check has passed.

- `deploy.sh` takes its snapshot while the old version still serves, and the site is open again as soon as `/health` answers. Neither leaves time for a check, so [writes are closed](#2-close-writes) in nginx.
- **Merging the release into `main` deploys it**, about five minutes later and without another question. Close writes before the merge.
- Run the commands on the VPS as `katrin`, in one `bash` session, in `/home/katrin/projects/roll`. They print counts only, no data of users.

## The check

Paste this function first. It compares two snapshots of `backup.sh`, before and after the upgrade, and changes nothing.

```bash
check() ( # check <snapshot before> <snapshot after>
  set -euo pipefail
  before="$1" after="$2" bad=0 catalogs=0
  note() { echo "BAD  $*"; bad=1; }
  ask() { sqlite3 -readonly "$@"; }
  tables() { # tables <old db> <new db> <name>
    local t old new differ
    [[ "$(ask "$2" 'PRAGMA integrity_check;')" == ok ]] || note "$3: integrity"
    [[ -z "$(ask "$2" 'PRAGMA foreign_key_check;')" ]] || note "$3: foreign keys"
    for t in $(ask "$1" "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name;"); do
      old="$(ask "$1" "SELECT group_concat(name) FROM pragma_table_info('$t');")"
      new="$old"
      case "$3/$t" in
        catalog*/films) old="${old/,iso,/,iso,iso,}" new="${new/,iso,/,iso_min,iso_max,}" ;; # equal bounds
        catalog*/rolls) old="$old,NULL" new="$new,exposure_index" ;;                          # no EI yet
      esac
      differ="$(ask "$2" "ATTACH '$1' AS old;
        SELECT (SELECT count(*) FROM (SELECT $old FROM old.$t EXCEPT SELECT $new FROM main.$t))
             + (SELECT count(*) FROM (SELECT $new FROM main.$t EXCEPT SELECT $old FROM old.$t))
             + abs((SELECT count(*) FROM old.$t) - (SELECT count(*) FROM main.$t));" 2>/dev/null)" || differ=unreadable
      [[ "$differ" == 0 ]] || note "$3: table $t, differences: $differ"
    done
  }
  tables "$before/auth.db" "$after/auth.db" accounts
  for old in "$before"/users/*/; do
    catalogs=$((catalogs + 1)) name="catalog $catalogs" new="$after/users/$(basename "$old")/"
    [[ -f "${new}roll.db" ]] || { note "$name: missing"; continue; }
    versions="$(ask "${old}roll.db" 'PRAGMA user_version;') $(ask "${new}roll.db" 'PRAGMA user_version;')"
    [[ "$versions" == "5 6" ]] || { note "$name: schema $versions instead of 5 6"; continue; }
    tables "${old}roll.db" "${new}roll.db" "$name"
    diff -rq "${old}sheets" "${new}sheets" >/dev/null || note "$name: contact sheets"
    echo "$name: $(ask "${new}roll.db" "SELECT (SELECT count(*) FROM rolls) || ' rolls, ' || (SELECT coalesce(sum(quantity), 0) FROM stock) || ' films in stock';")"
  done
  for new in "$after"/users/*/; do
    [[ -d "$before/users/$(basename "$new")" ]] || note "a new catalog"
  done
  [[ "$bad" == 0 && "$catalogs" -gt 0 ]] && echo "CHECK PASSED: $catalogs catalogs"
)
```

It compares every row of every table, the accounts and the bytes of the contact sheets. Only the line `CHECK PASSED` means success. One `BAD` can be harmless: `a new catalog` appears when a signed-in user without one opens the site.

## 1. Rehearse on a copy

Any day before the release, after the change is in `next`. Users notice nothing.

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
  git archive "$sha" | docker build --quiet -t roll:rehearsal -
  copy="$(mktemp -d /srv/backups/roll/.rehearsal.XXXXXX)"
  cp "$snap/auth.db" "$copy/"
  for user in "$snap"/users/*/; do
    mkdir -p "$copy/users/$(basename "$user")/.roll/sheets"
    cp "$user/roll.db" "$copy/users/$(basename "$user")/.roll/"
    cp -R "$user/sheets/." "$copy/users/$(basename "$user")/.roll/sheets/"
  done
  time docker run --rm --network none --user "$(id -u):$(id -g)" -v "$copy:/data" roll:rehearsal \
    python -c 'from pathlib import Path; from roll.app.workspace import db; [db.connect(path.parents[1]).close() for path in Path("/data/users").glob("*/.roll/roll.db")]'
  check "$snap" "$(ROLL_DATA="$copy" ROLL_BACKUPS="$copy/after" scripts/backup.sh)"
  ```

- [ ] `CHECK PASSED`. Then delete the copy, it holds data of users: `rm -rf "$copy"; docker image rm roll:rehearsal`.

**Stop here** if anything says `BAD`. Production was not touched.

## 2. Close writes

Choose a quiet hour. Writes stay closed for about 15 minutes. Pages can still be read. Saving answers "The server could not do this. Try again." and keeps what was typed.

- [ ] Do not use cockpit for Roll until the end: its admin API does not go through nginx.
- [ ] Refuse every request that can write. Signing in and invitations write with GET.

  ```bash
  site=/etc/nginx/sites-available/roll.finpipe.net.conf
  sudo cp "$site" /root/roll.nginx.before
  printf '%s\n' 'if ($request_method !~ ^(GET|HEAD)$) { return 503; }' 'if ($uri ~ ^/(auth|invite)/) { return 503; }' |
    sudo tee /etc/nginx/snippets/roll-read-only.conf >/dev/null
  sudo sed -i '/server_name roll.finpipe.net;/a include snippets/roll-read-only.conf;' "$site"
  sudo nginx -t && sudo systemctl reload nginx
  ```

- [ ] Prove it. The answers must be `503`, `503` and `200`. Without the block the first one is not 503.

  ```bash
  curl -s -o /dev/null -w '%{http_code}\n' -X POST https://roll.finpipe.net/api/stock
  curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/auth/telegram
  curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/health
  ```

- [ ] Wait a minute for uploads that had started, then take **the** snapshot, the one to go back to, and copy it off the server.

  ```bash
  sleep 60; snap="$(scripts/backup.sh)"; echo "$snap"
  ```

## 3. Deploy and check

- [ ] Merge the release pull request `next` → `main` with a merge commit, and watch **↗️ Release** until it ends with `deployed: OK`.
- [ ] Compare the data with the snapshot.

  ```bash
  check "$snap" "$(scripts/backup.sh)"
  ```

- [ ] One `Database upgraded` per catalog, from 5 to 6, and no errors.

  ```bash
  docker compose logs --no-log-prefix roll | grep -c '"Database upgraded"'
  docker compose logs --no-log-prefix roll | grep -E '"level": "(ERROR|CRITICAL)"'
  ```

- [ ] Look at the Archive, the Fridge and a roll in the browser. Nothing has an EI yet.

**Go** only with `CHECK PASSED`, no errors and pages that look right. Otherwise [restore](#5-go-back) while writes are still closed: nothing is lost then.

## 4. Open writes

- [ ] Bring the site back and check that the first answer is no longer 503.

  ```bash
  sudo cp /root/roll.nginx.before "$site" && sudo rm /etc/nginx/snippets/roll-read-only.conf
  sudo nginx -t && sudo systemctl reload nginx
  curl -s -o /dev/null -w '%{http_code}\n' -X POST https://roll.finpipe.net/api/stock
  ```

- [ ] In your own catalog set an EI on a roll, reload, and clear it.
- [ ] Look at the errors in the log again after an hour and the next day. Keep the snapshot until then: snapshots live 30 days.

## 5. Go back

| What happened | What to do | What is lost |
|---|---|---|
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
