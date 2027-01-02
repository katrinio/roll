# Deployment

`rl serve` runs the web catalog on a server: every user signs in with Telegram and gets a private catalog, a SQLite database and the contact sheets, no scans. Originals stay on your computer. The browser reads a folder or files, JPEG or TIFF, draws the contact sheet and sends only that JPEG with the metadata. The sheet shows the names of the files, and the folder name is offered as the roll name.

The setup follows the other apps on the VPS: Docker Compose, nginx with certbot on the host, data in `/srv/data`, `scripts/deploy.sh`.

| Item | Value |
|---|---|
| Address | `https://roll.finpipe.net`, Telegram sign-in |
| Container | `roll`, `127.0.0.1:8020` → `8000`, user `1000:1000` |
| Data | `/srv/data/roll/auth.db` and a catalog per user: `/srv/data/roll/users/<user id>/.roll/roll.db` and `.roll/sheets/<uuid>.jpg` |
| Secrets | Infisical `prod /roll`, read by `scripts/secrets.sh` |
| Snapshots | `/srv/backups/roll/<UTC time>/` with `roll.db` and `sheets/` |
| Code | `/home/katrin/projects/roll`, a clone of this repository |
| Health | `GET /health` with `Host: roll.finpipe.net` |

The nginx site and the daily snapshot timer live in `the-hub-infra`: `nginx/roll.finpipe.net.conf` and `backup/systemd/the-hub-roll-backup.*`.

## Server mode

- Host must be the public host and every write must come from the public origin with the `X-Roll` header, as in local mode. nginx sets `Host`.
- Every page and API call needs a session; [sign-in and users](#sign-in-and-users) describes it. Only `/health`, the sign-in pages and the static files answer without one.
- No route takes a server path: the folder picker, path preview and import, **Add scans** and building a sheet from scans are off. `scans_dir` is kept as metadata and never read on the server.
- **Import scans** and **Add contact sheet** on a roll page draw the sheet in the browser with the layout of `rl sheet`. A folder or single files can mix `.jpg`, `.jpeg`, `.tif` and `.tiff` in any case. Unreadable scans are left out and listed with the reason; other files are left out and listed by name.
- TIFF scans are decoded by `tiff.js`, which ships with Roll; there is no CDN or npm package. Each file is decoded in its own Web Worker, which ends when the file is done, fails, takes over five minutes, or another selection replaces this one. Only the thumbnail leaves the worker.
- Supported TIFF: 8- or 16-bit RGB or greyscale, BlackIsZero or WhiteIsZero, alpha, little- or big-endian, strips or tiles, no compression, LZW, Deflate or PackBits, horizontal predictor, orientation 1–8. Only the first image of a file is read.
- Refused by name: BigTIFF, JPEG, CCITT, Zstandard and other compressions, CMYK, Lab, YCbCr, palette, 1- or 4-bit, 32-bit or floating-point samples, separate colour planes, the floating-point predictor. Convert such scans to 8- or 16-bit RGB TIFF or to JPEG.
- An embedded ICC profile is converted to sRGB by the browser. Roll checks once that the browser does this; if it does not, or the profile is unreadable or does not match the image, the scan is drawn without conversion and the status says that colours may differ.
- A sheet attached to a loaded or processing roll archives it. A failed roll stays failed.
- The sheet shows the date, film and camera from when it was made. Editing them later keeps the stored sheet as it is; **Replace contact sheet** with the scans draws it again with the new title.

### Sign-in and users

Design and reasons: [design-multi-user.md](design-multi-user.md).

- **Sign-in.** `/login` sends the browser to Telegram (OpenID Connect with PKCE) and back to `/auth/telegram/callback`. Roll checks the ID token's signature, audience, issuer and nonce, then starts a session. `auth.db` holds the SHA-256 of its token; the token itself is only in the `__Host-roll_session` cookie. A session ends after 14 days without a request and 30 days after the sign-in. **Sign out** in the header ends the session of this browser only. Disabling a user ends all their sessions at once, and enabling brings none back: the user signs in again. To end every session of everyone, stop Roll, run `scripts/revoke-sessions.sh /srv/data/roll/auth.db` and start Roll.
- **Catalogs.** `/srv/data/roll/auth.db` holds users, sessions, invitations and the registration mode. Each user's catalog is `users/<user id>/`, made on their first request. One user never reaches another user's rolls or sheets.
- **Registration.** `invite` (default): a new user needs a link `/invite/<code>`; a code works once within a day. The code goes on to the sign-in page and its button, so a link opened in Telegram's built-in browser and finished in another browser still counts. `open`: anyone with Telegram. `closed`: nobody new. New users are approved at once while fewer than `ROLL_REGISTRATION_LIMIT` (5) users are approved and, in `open`, fewer than `ROLL_DAILY_REGISTRATION_LIMIT` (3) today. Over a limit they stay pending until approved. The owner, test accounts and disabled users count towards the total. The mode, invitations and approvals are managed from cockpit.
- **Owner.** The Telegram user `ROLL_OWNER_TELEGRAM_ID` is always approved, even in `closed`. On the owner's first sign-in the single catalog of earlier versions, `/srv/data/roll/.roll`, moves into the owner's folder. If the move fails, the next request or the next start tries again; an empty catalog never takes its place.
- **Admin API.** Cockpit calls `/admin-api/` ([contract](design-multi-user.md#admin-api)) on `http://roll:8000` over the external Docker network `hub`, with `Authorization: Bearer $ROLL_ADMIN_TOKEN` and `Host: roll.finpipe.net`. Without the token the API answers 404. nginx answers 404 to `/admin-api/` from outside.

| Variable | Meaning |
|---|---|
| `ROLL_TELEGRAM_CLIENT_ID`, `ROLL_TELEGRAM_CLIENT_SECRET` | the Telegram OpenID client of Hub Bot, shared with postbox and cockpit |
| `ROLL_OWNER_TELEGRAM_ID` | your numeric Telegram ID |
| `ROLL_ADMIN_TOKEN` | bearer token of the admin API: the value of `COCKPIT_TOKEN_ROLL` in Infisical `prod /cockpit` |
| `ROLL_REGISTRATION_LIMIT`, `ROLL_DAILY_REGISTRATION_LIMIT` | 5 and 3 when unset |
| `ROLL_POSTHOG_KEY` | project token of PostHog EU for [analytics](analytics.md); analytics is off without it |
| `ROLL_ANALYTICS_EXCLUDE` | numeric Telegram IDs of test accounts, separated by commas, that analytics ignores; `rl serve` refuses to start with a username here |

`rl serve` refuses to start without the Telegram client. Set the owner too: without one, nobody can sign in while the mode is `invite`.

Roll does not read `ROLL_SECRET` any more. Versions up to 0.32 sign their session cookies with it, so it stays in Infisical while a [rollback](#rollback) to them is possible.

### Size limits

| Limit | Value | Where |
|---|---|---|
| Contact sheet JPEG | 15 MiB | browser before sending, server after decoding |
| Base64 body | about 20 MiB | JSON body of the upload |
| Request body | 20 MiB + 64 KiB | Roll refuses a larger or missing `Content-Length` with 413 before reading the body |
| nginx `client_max_body_size` | 21m | refuses larger bodies before they reach Roll |
| Image side | 20,000 px | server |
| TIFF scan | 500 megapixels, 1,000,000 px per side | browser |
| TIFF strip or tile | 64 MiB decoded, 64 MiB compressed | browser, checked while decompressing |
| TIFF tiles together | 1,000 megapixels, with the parts outside the image | browser |

A 36-frame sheet is about 3,000 × 2,300 px and 2 to 4 MB.

### Saving a sheet

The sheet is written to a hidden temporary file and renamed to `<uuid>.jpg.new` inside the database transaction, then to `<uuid>.jpg` after the commit. If anything fails before the commit, both files are removed and the old sheet stays. At startup `rl serve` finishes a `.new` file whose roll exists (and archives it unless it failed) and deletes one whose roll does not, so a crash never leaves a roll pointing at half a sheet. A failed final rename keeps the old sheet until the next start.

## First deployment

Do these once, on the VPS, as `katrin`. Nothing here touches your computer.

1. **DNS.** An `A` record `roll.finpipe.net` → the VPS address. Check with `dig +short roll.finpipe.net`.
2. **Code.** The repository is private, so the VPS reads it with its own read-only deploy key, as for the other apps:

   ```sh
   ssh-keygen -t ed25519 -N '' -C 'the-hub roll read-only' -f ~/.ssh/roll_github
   printf 'Host github-roll\n    HostName github.com\n    User git\n    IdentityFile ~/.ssh/roll_github\n    IdentitiesOnly yes\n' >> ~/.ssh/config
   gh repo deploy-key add roll_github.pub -R katrinio/roll --title 'the-hub VPS (read-only)'   # on your computer
   git clone git@github-roll:katrinio/roll.git /home/katrin/projects/roll
   ```

   Any commit with `scripts/deploy.sh` will do: the deployment checks out the release itself.
3. **nginx and HTTPS.** Copy `nginx/roll.finpipe.net.conf` from `the-hub-infra` to `/etc/nginx/sites-available/roll.finpipe.net` (without `.conf`), link it into `sites-enabled`, then:

   ```sh
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx --redirect -d roll.finpipe.net
   ```

   Open the site only after certbot has added HTTPS: the session cookie is sent only over HTTPS.
4. **Telegram and secrets.** In @BotFather, allow the redirect URI `https://roll.finpipe.net/auth/telegram/callback` in Hub Bot's web login. Put the [variables](#sign-in-and-users) into Infisical `prod /roll`, and the machine identity that reads them into `~/.config/infisical/roll-auth.env` on the VPS (`INFISICAL_CLIENT_ID`, `INFISICAL_CLIENT_SECRET`, `INFISICAL_PROJECT_ID`, `chmod 600`). Create the Docker network once: `docker network create hub`. `scripts/compose.sh` runs Docker Compose with these secrets; `deploy.sh` and `restore.sh` read them in the same way. Only names that start with `ROLL_` are read.
5. **Snapshots.** Copy `the-hub-roll-backup.service` and `.timer` from `the-hub-infra/backup/systemd/` to `/etc/systemd/system/`, then `sudo systemctl daemon-reload && sudo systemctl enable --now the-hub-roll-backup.timer`. The service only runs after the first deployment has created the catalog.
6. **Automatic deployment.** Set up the deploy key, the environment and the secrets: [one-time setup](#one-time-setup).
7. **Start.** The first release on `main` deploys itself. By hand, run **🚀 Deploy** or `scripts/deploy.sh <tag or commit>`. When no version has been deployed and `/srv/data/roll` does not exist, `deploy.sh` creates an empty catalog with `rl init` in the new image. It then starts the container on `127.0.0.1:8020` and waits for `/health`.
8. **Check.**

   ```sh
   curl -s https://roll.finpipe.net/health                                        # {"status":"ok"}
   curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/api/rolls   # 401
   curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/            # 303 to /login
   sudo systemctl start the-hub-roll-backup.service && ls /srv/backups/roll
   ```

   Add an HTTP monitor for `https://roll.finpipe.net/health` in Uptime Kuma. Then sign in with Telegram: as the owner you get the catalog.

### Moving an existing catalog instead

To start from a local archive, make the catalog folder with `rl publish ~/roll-catalog` on the Mac, copy it with `rsync -a ~/roll-catalog/ the-hub:/srv/data/roll-import/`, and on the VPS run `test ! -e /srv/data/roll && mv /srv/data/roll-import /srv/data/roll` before step 7. Your first sign-in as the owner moves it into your folder. `rl publish` refuses an existing folder, and the `test` keeps a live catalog from being replaced. After that, keep cataloguing on the server only.

## Automatic deployment

`release.yml` runs on every push to `main`: the tests, then semantic-release, then `deploy.yml` with the new tag, such as `v0.9.0`. A push without a release (`docs:`, `ci:`, `refactor:` only) deploys nothing. Merges into `next` never deploy.

`deploy.yml` connects to the VPS with a key that may only run `scripts/deploy.sh`, and passes the version as its argument. The workflow keeps no deployment logic of its own. Its log, which everyone can read, shows the script's output without user IDs, and a failure shows as an error on the run.

- **Environment `production`.** Every run uses it, so its secrets and protection rules apply. One deployment runs at a time; a new one waits and never cancels a running one.
- **By hand.** Run **Actions → 🚀 Deploy → Run workflow** with a release tag or commit SHA. Use the same form to roll back to an earlier release.

### One-time setup

1. **Deploy key.** On your computer:

   ```sh
   ssh-keygen -t ed25519 -N '' -C roll-deploy@github-actions -f roll_deploy
   ```

   On the VPS, append `roll_deploy.pub` to `/home/katrin/.ssh/authorized_keys` as one line, restricted to the deploy script:

   ```text
   restrict,command="/home/katrin/projects/roll/scripts/deploy.sh" ssh-ed25519 AAAA... roll-deploy@github-actions
   ```

   `restrict` turns off the terminal and port, agent and X11 forwarding. `command` runs only the deploy script, whatever the client asks; the script accepts only `v1.2.3` or a commit SHA. The `katrin` user needs what the script uses: the `docker` group, which it has, and write access to `/home/katrin/projects/roll`, `/srv/data/roll` and `/srv/backups/roll`.
2. **Host key.** On the VPS, `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` prints the fingerprint. On your computer, run `ssh-keyscan -t ed25519 <VPS address>` and check its output with `ssh-keygen -lf -`; the fingerprints must match.
3. **Environment and secrets.** In **Settings → Environments**, create `production`. Allow deployments only from `main` and tags `v*`. Add a required reviewer if every deployment should wait for approval. Add these environment secrets:

   | Secret | Value |
   |---|---|
   | `VPS_HOST` | the VPS address |
   | `VPS_USER` | `katrin` (default) |
   | `VPS_PORT` | `22` (default) |
   | `VPS_DEPLOY_KEY` | the private key `roll_deploy` |
   | `VPS_KNOWN_HOSTS` | the checked `ssh-keyscan` line |

   Then delete the private key from your computer.

## Update

A release on `main` deploys itself. By hand, on the VPS:

```sh
cd /home/katrin/projects/roll
scripts/deploy.sh <new tag or commit>
```

The script:

1. reads the secrets from Infisical and checks that none is missing that the new or the running version needs to start;
2. checks out the version and builds the image `roll:<commit>` while the old container keeps serving;
3. stops the old container and takes a snapshot, so nothing is written after it;
4. starts the new container and waits for `/health`.

Infisical is asked only in step 1. What it gave stays in the memory of the script and is used for the start and for a rollback, so Infisical may fail later.

During steps 3 and 4 nginx answers pages with 503 and "We're updating Roll". For this the script puts files into `/run/hub-maintenance`, which nginx reads only when Roll does not answer, and deletes them when it ends: after a success, a failure or a rollback. Files of a killed deployment stop counting within 17 minutes. Without the folder the script prints a warning and goes on, and pages show "Temporarily unavailable". The page and its rules are in `hub-infra`: `nginx/snippets/unavailable.conf`.

The data folder is a volume, so the update never touches it. The deployed commit is written to `.roll-current`, the one before it to `.roll-previous`.

A release with a new schema upgrades `auth.db` and every catalog when `rl serve` starts, after the snapshot of step 3. Before its upgrade each database is also copied next to itself: a catalog to its `.roll/backups`, `auth.db` to `/srv/data/roll/backups`. Without the copy the upgrade does not start.

If Infisical does not answer, a secret is missing or the build fails, the old container was never stopped. The error names the missing variable. If the snapshot fails or the connection is lost before step 4, the script starts it again. If the new version does not answer `/health` within a minute, the script stops it, starts the version that ran before and fails with an error. If the failed version had already changed the schema version, the older one could not open the database, so the script first restores the snapshot of step 3 with `scripts/restore.sh`: the data it replaces is moved to `/srv/data/roll.before-restore-<time>`, never deleted. Without a schema change the database is left as it is.

The VPS runs the `scripts/deploy.sh` that is checked out before the update, so a change of this script takes effect one release later.

## Rollback

Run **🚀 Deploy** by hand with the earlier tag. On the VPS you can also run:

```sh
scripts/deploy.sh "$(cat .roll-previous)"
```

This checks out and starts the earlier version. Its image is usually still cached. The data stays as it is. To also return the data to an earlier state, restore a snapshot, as described below.

A version with an older schema cannot open an upgraded database. Rolling back across a migration fails its healthcheck, and the script starts the current version again after a few minutes. From version 3 of `auth.db` back to 0.32.0 use the block below. Any other step to an older schema needs the snapshot taken before the upgrade, and changes made since then are lost.

Version 3 of `auth.db` only adds the table of sessions, so going back to 0.32.0 needs no snapshot and loses nothing but the sessions: everyone signs in again. The catalogs keep schema 6, which 0.32.0 reads, and everything written since. Version 0.32.0 accepts every cookie signed with `ROLL_SECRET`, also those of users who have signed out. So **replace `ROLL_SECRET` in Infisical first** (`openssl rand -hex 32`). Then:

```sh
scripts/compose.sh config --environment | grep -qE '^ROLL_SECRET=.{32}' &&
  docker compose stop roll &&
  scripts/backup.sh &&
  sqlite3 -bail /srv/data/roll/auth.db "BEGIN IMMEDIATE;
    DROP TABLE IF EXISTS sessions;
    PRAGMA user_version = 2; COMMIT;" &&
  scripts/deploy.sh v0.32.0
```

The first line checks that Infisical answers and has a key of at least 32 characters, which 0.32.0 needs. If the block ends there, without a snapshot, nothing was changed. Keep a copy of the block: after it the checkout is 0.32.0, whose docs do not have it. If it fails or the connection is lost, Roll may be stopped, or either version may run. No catalog was changed. There are two ways on, whatever runs:

- to finish going back, run the whole block again;
- to stay with the newer version, `scripts/deploy.sh <its tag>`. It upgrades `auth.db` again and puts the checkout right.

Do not go back further than 0.32.0 this way: earlier versions cannot open catalogs of schema 6.

An automatic rollback of `scripts/deploy.sh` to 0.32.0 restores the snapshot taken before the upgrade, and uses the key too. The script of 0.32.0 takes that snapshot while Roll still serves: what is saved after it is missing after the rollback and stays only in `/srv/data/roll.before-restore-<time>`. So close writes before the release that brings version 3. Also replace the key right before that release, and again before every further attempt. A user disabled after that snapshot is active again: check the blocked users in cockpit.

Versions before the Telegram sign-in read only `/srv/data/roll/.roll`. Once the owner has signed in, that catalog lives in the owner's folder, and such a version finds nothing. Going back to it means restoring the snapshot taken before the deployment that brought the sign-in. Once the new version runs, remove nginx Basic auth in `the-hub-infra`, so invited users reach `/invite/<code>`, and close `/admin-api/` there with `location /admin-api/ { return 404; }`.

## Backups and restore

`scripts/backup.sh` copies `auth.db` and then every catalog with the SQLite backup API, checks each copy, and hard-links each catalog's sheets next to it: `auth.db`, `users/<user id>/roll.db` and `users/<user id>/sheets/`. A catalog not yet moved to its owner keeps the earlier layout, `roll.db` and `sheets/` at the top, which the `restore.sh` of earlier versions reads. Taking a database before its sheets means every roll in the copy finds its sheet. It runs before every deployment and daily from the timer, and keeps snapshots, which only their owner can read, for 30 days (`ROLL_BACKUP_DAYS`). Snapshots on the same disk do not survive its loss. Until the off-site backup in `the-hub-infra` exists, copy them from your computer now and then: `rsync -a the-hub:/srv/backups/roll/ ~/roll-backups/`.

Restoring replaces all data: everything saved after the snapshot disappears from Roll and stays only in the folder set aside. The running version must be the one that made the snapshot, or a newer one. To return to 0.32.0 and a snapshot of it, first go back with the block in [Rollback](#rollback), then restore. This matters for snapshots with sessions: the `restore.sh` of 0.32 and earlier does not end them, and a session that was ended would work again after the next update.

```sh
cd /home/katrin/projects/roll
scripts/restore.sh /srv/backups/roll/<UTC time>
```

The script checks the snapshot and the secrets, ends the sessions in a copy of its `auth.db` with `scripts/revoke-sessions.sh`, stops the container, moves the current data aside to `/srv/data/roll.before-restore-<time>`, copies the snapshot in, starts the container and waits for `/health`. Only their owner can read the restored data and the set-aside folder. Delete the set-aside folder once the catalog looks right. Everyone signs in again: the snapshot may hold sessions that were ended after it was made. A user disabled after the snapshot is active again and can sign in, so check the blocked users in cockpit right away.

### Only the accounts

If only `auth.db` has to go back, use the copy made before its upgrade. Everything in it returns to that moment: later sign-ups, invitations, approvals, blocks and answers about analytics are lost, and everyone signs in again. Check the blocked users in cockpit right away. Someone who signed up since gets a new, empty catalog; the old one stays in `users/`.

```sh
(
  set -eu
  cd /srv/data/roll
  copy=backups/auth-TIME-vOLD.db
  test -s "$copy"
  test "$(sqlite3 "$copy" 'PRAGMA integrity_check;')" = ok
  sqlite3 "$copy" 'SELECT count(*) FROM users;'
  cp "$copy" auth.restored
  /home/katrin/projects/roll/scripts/revoke-sessions.sh auth.restored
  aside="auth-before-restore-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir "$aside"
  (cd /home/katrin/projects/roll && docker compose stop roll)
  mv auth.db* "$aside"/
  mv auth.restored auth.db
  (cd /home/katrin/projects/roll && docker compose start roll && scripts/healthcheck.sh)
  echo Restored
)
```

Put the name of the copy into the fourth line. The block stops at the first error and has worked only if it ends with `Restored`. The copy is checked before the container stops. `auth.db*` takes `auth.db-journal` along, which would damage the restored file.

If it stops and `auth.db` is missing, Roll would start with an empty one: first move the files back from the `auth-before-restore-` folder. The same version of Roll starts and upgrades `auth.db` again. To go back to an earlier version, see [Rollback](#rollback).

## Logs and health

- `docker compose logs -f roll`: one JSON record per line. Logs rotate at 3 × 10 MB and carry the `com.katrin.logs.app=roll` label for Alloy.
- `docker compose ps` shows the healthcheck. From the host: `curl -H 'Host: roll.finpipe.net' http://127.0.0.1:8020/health`.
- `https://roll.finpipe.net/health` answers without a password, for Uptime Kuma; it shows only `{"status": "ok"}`.

`rl serve` writes its logs with [hub-kit](https://github.com/katrinio/hub-kit/blob/main/docs/logging.md). Every record has `timestamp`, `level`, `service`, `version`, `component` and `message`; the records of one request share its `request_id`, which the answer carries as `X-Request-ID`. `LOG_LEVEL` is `INFO` by default.

| `message` | Level | Fields |
|---|---|---|
| `Request finished` | INFO | `method`, `route`, `status`, `duration_ms`; not written for a successful `/health` |
| `Request failed` | ERROR | `stack`: a database or disk error |
| `Exception in ASGI application` | ERROR | `stack`: an unexpected error |
| `Server cannot start` | CRITICAL | `reason`: a refused setting or database |
| `Database upgraded` | INFO | `database` (`accounts` or `catalog`), `old`, `new`, `copy` |
| `Interrupted contact sheet finished`, `Interrupted contact sheet removed` | WARNING | `roll_id` |
| `Roll imported`, `Contact sheet saved` | INFO | `roll_id` |
| `Telegram sign-in failed` | WARNING | `reason`: `state` or the kind of the error |
| `Sign-in refused` | WARNING | `reason`: `closed`, `invite`, `pending`, `disabled` |
| `Session started` | INFO | `session_id` |
| `Session ended` | INFO | `session_id`, `reason`: `logout`, or `replaced` by a new sign-in in the same browser |
| `Sessions ended` | INFO | `count`, `reason`: `disabled` |
| `Session refused` | INFO | `session_id`, `reason`: `idle` or `expired` |
| `Session not refreshed` | WARNING | `session_id`, `stack`: a database error; the request went on |
| `Old sessions not deleted` | WARNING | `stack`: a database error; the sign-in went on |

The messages and fields of Roll never hold a real address, a code, a cookie, a secret, a name, a Telegram ID or what a user typed. New records keep to this: a constant `message`, and counts, fixed words, a `roll_id` or a `session_id`, the number of a row, in fields. Never the token of a session or its digest.

A `stack` holds the text of the error as it is. The values of known secrets and the id of a user in a path (`<user>`) are hidden there, but an unexpected error could still quote other data. Look through a `stack` before showing it to anyone.

- **Find failures by `level`, not by `status`.** Roll answers 400 when the disk or a database fails.
- **`route` is a template,** such as `/invite/{code}`. Requests refused before routing (401, 403) and static files have `<unmatched>`.

```sh
docker compose logs --no-log-prefix roll | grep -E '"level": "(ERROR|CRITICAL)"'
docker compose logs --no-log-prefix roll | grep '"request_id": "<id>"'
docker compose logs --no-log-prefix roll | grep '"level": "ERROR"' | tail -1 | python3 -m json.tool
```

### Logs of a failed deployment

The output of a deployment is public on GitHub, so `scripts/healthcheck.sh` does not print the logs of a version that does not start. It saves them on the server before the rollback removes the container, and prints only the path: `.roll-failed/<UTC time>-<commit>.log` in the checkout. Only the owner can read the folder (`700`) and the files (`600`). They are kept for 14 days: `scripts/backup.sh`, which runs daily and before every deployment, deletes older ones.

## Frontend assets and icons

Roll serves HTML with `Cache-Control: no-cache`. At application startup it snapshots
static file bytes and computes their SHA-256 bundle identifier. CSS, JavaScript,
favicons and the installation manifest use `/assets/<hash>/...` URLs with
`public, max-age=31536000, immutable`. Relative CSS and manifest links stay within
that bundle. Unknown bundle URLs return 404. Restart the process after changing
static files. A normal reload obtains the current bundle; rollback restores the
previous bundle URLs. No service worker or user-data cache is installed.

The footer displays the same application version used by the backend. Development
builds can share an application version and still have different asset hashes.
API responses and replaceable contact sheets keep `no-store`. The nginx template
in `the-hub-infra/nginx/roll.finpipe.net.conf` passes these headers through. Do not
add blanket `expires`, `proxy_cache`, or override `Cache-Control` in that location.

Supplied Roll icons are copied unchanged. Favicons switch between the charcoal
light-theme mark and beige dark-theme mark. The charcoal ICO is the fallback.
Apple and Android installation use the dark set; installed icons do not switch
with the browser theme. Only the 180px Apple icon and 192/512px regular and maskable
Android icons are packaged, alongside the two 32px favicons and fallback ICO.
