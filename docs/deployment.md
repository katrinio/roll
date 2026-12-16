# Deployment

`rl serve` runs the web catalog on a server: one SQLite database and the contact sheets, no scans. Originals, their folders and names stay on your computer. The browser reads a folder of JPEG or TIFF scans, draws the contact sheet and sends only that JPEG with the metadata.

The setup follows the other apps on the VPS: Docker Compose, nginx with certbot on the host, data in `/srv/data`, `scripts/deploy.sh`.

| Item | Value |
|---|---|
| Address | `https://roll.finpipe.net`, Basic auth in nginx |
| Container | `roll`, `127.0.0.1:8020` → `8000`, user `1000:1000` |
| Data | `/srv/data/roll/.roll/roll.db` and `/srv/data/roll/.roll/sheets/<uuid>.jpg` |
| Snapshots | `/srv/backups/roll/<UTC time>/` with `roll.db` and `sheets/` |
| Code | `/home/katrin/projects/roll`, a clone of this repository |
| Health | `GET /health` with `Host: roll.finpipe.net` |

The nginx site, the htpasswd file and the daily snapshot timer live in `the-hub-infra`: `nginx/roll.finpipe.net.conf` and `backup/systemd/the-hub-roll-backup.*`.

## Server mode

- Host must be the public host and every write must come from the public origin with the `X-Roll` header, as in local mode. nginx sets `Host`, and Basic auth guards every page and API call.
- No route takes a server path: the folder picker, path preview and import, **Add scans** and building a sheet from scans are off. `scans_dir` is kept as metadata and never read on the server.
- **Import scans** and **Add contact sheet** on a roll page draw the sheet in the browser with the layout of `rl sheet`. A folder or single files can mix `.jpg`, `.jpeg`, `.tif` and `.tiff` in any case. Unreadable scans are left out and listed with the reason.
- TIFF scans are decoded by `tiff.js`, which ships with Roll; there is no CDN or npm package. Each file is decoded in its own Web Worker, which ends when the file is done, fails, takes over five minutes, or another selection replaces this one. Only the thumbnail leaves the worker.
- Supported TIFF: 8- or 16-bit RGB or greyscale, BlackIsZero or WhiteIsZero, alpha, little- or big-endian, strips or tiles, no compression, LZW, Deflate or PackBits, horizontal predictor, orientation 1–8. Only the first image of a file is read.
- Refused by name: BigTIFF, JPEG, CCITT, Zstandard and other compressions, CMYK, Lab, YCbCr, palette, 1- or 4-bit, 32-bit or floating-point samples, separate colour planes, the floating-point predictor. Convert such scans to 8- or 16-bit RGB TIFF or to JPEG.
- An embedded ICC profile is converted to sRGB by the browser. Roll checks once that the browser does this; if it does not, or the profile is unreadable or does not match the image, the scan is drawn without conversion and the status says that colours may differ.
- A sheet attached to a loaded roll marks it processed.
- The sheet shows the date, film and camera from when it was made. Editing them later keeps the stored sheet as it is; **Replace contact sheet** with the scans draws it again with the new title.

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

A 36-frame sheet is about 3,000 × 2,300 px and 2 to 4 MB.

### Saving a sheet

The sheet is written to a hidden temporary file and renamed to `<uuid>.jpg.new` inside the database transaction, then to `<uuid>.jpg` after the commit. If anything fails before the commit, both files are removed and the old sheet stays. At startup `rl serve` finishes a `.new` file whose roll exists (and marks a loaded roll processed) and deletes one whose roll does not, so a crash never leaves a roll pointing at half a sheet. A failed final rename keeps the old sheet until the next start.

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
3. **nginx, HTTPS and the password.** Copy `nginx/roll.finpipe.net.conf` from `the-hub-infra` to `/etc/nginx/sites-available/`, link it into `sites-enabled`, then:

   ```sh
   sudo htpasswd -c /etc/nginx/roll.htpasswd katrin
   sudo nginx -t && sudo systemctl reload nginx
   sudo certbot --nginx --redirect -d roll.finpipe.net
   ```

   Open the site only after certbot has added HTTPS, so the password never travels in plain HTTP.
4. **Snapshots.** Copy `the-hub-roll-backup.service` and `.timer` from `the-hub-infra/backup/systemd/` to `/etc/systemd/system/`, then `sudo systemctl daemon-reload && sudo systemctl enable --now the-hub-roll-backup.timer`. The service only runs after the first deployment has created the catalog.
5. **Automatic deployment.** Set up the deploy key, the environment and the secrets: [one-time setup](#one-time-setup).
6. **Start.** The first release on `main` deploys itself. By hand, run **🚀 Deploy Roll** or `scripts/deploy.sh <tag or commit>`. When no version has been deployed and `/srv/data/roll` does not exist, `deploy.sh` creates an empty catalog with `rl init` in the new image. It then starts the container on `127.0.0.1:8020` and waits for `/health`.
7. **Check.**

   ```sh
   curl -s https://roll.finpipe.net/health                                        # {"status":"ok"}
   curl -s -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/api/rolls   # 401
   curl -s -u katrin -o /dev/null -w '%{http_code}\n' https://roll.finpipe.net/  # 200
   sudo systemctl start the-hub-roll-backup.service && ls /srv/backups/roll
   ```

   Add an HTTP monitor for `https://roll.finpipe.net/health` in Uptime Kuma.

### Moving an existing catalog instead

To start from a local archive, make the catalog folder with `rl publish ~/roll-catalog` on the Mac, copy it with `rsync -a ~/roll-catalog/ the-hub:/srv/data/roll-import/`, and on the VPS run `test ! -e /srv/data/roll && mv /srv/data/roll-import /srv/data/roll` before step 6. `rl publish` refuses an existing folder, and the `test` keeps a live catalog from being replaced. After that, keep cataloguing on the server only.

## Automatic deployment

`release.yml` runs on every push to `main`: the tests, then semantic-release, then `deploy.yml` with the new tag, such as `v0.9.0`. A push without a release (`docs:`, `ci:`, `refactor:` only) deploys nothing. Merges into `next` never deploy.

`deploy.yml` connects to the VPS with a key that may only run `scripts/deploy.sh`, and passes the version as its argument. The workflow keeps no deployment logic of its own. Its log shows the script's output, and a failure shows as an error on the run.

- **Environment `production`.** Every run uses it, so its secrets and protection rules apply. One deployment runs at a time; a new one waits and never cancels a running one.
- **By hand.** Run **Actions → 🚀 Deploy Roll → Run workflow** with a release tag or commit SHA. Use the same form to roll back to an earlier release.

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

1. checks out the version;
2. builds the image `roll:<commit>` while the old container keeps serving;
3. takes a snapshot;
4. restarts the container and waits for `/health`.

The data folder is a volume, so the update never touches it. The deployed commit is written to `.roll-current`, the one before it to `.roll-previous`.

A release with a new schema upgrades the database when `rl serve` starts, after the snapshot of step 3 and its own copy in `/srv/data/roll/.roll/backups`.

If the new version does not answer `/health` within a minute, the script starts the version that ran before and fails with an error. If the failed version had already changed the schema version, the older one could not open the database, so the script first restores the snapshot of step 3 with `scripts/restore.sh`: the data it replaces is moved to `/srv/data/roll.before-restore-<time>`, never deleted. Without a schema change the database is left as it is.

The VPS runs the `scripts/deploy.sh` that is checked out before the update. The script that restores the snapshot arrives with 0.9.0, so the deployment that brings it must not be the one that migrates the database. Before merging the 0.9.0 release, deploy once by hand the commit at the head of the `deploy/bootstrap-0.9.0` branch: the application of 0.8.1 (schema 1) with the deployment scripts of 0.9.0. The old script deploys it like any version. The release is then deployed with the new script and rolled back automatically if it fails. Check on the VPS that `grep -c 'schema()' ~/projects/roll/scripts/deploy.sh` prints 1 before merging.

## Rollback

Run **🚀 Deploy Roll** by hand with the earlier tag. On the VPS you can also run:

```sh
scripts/deploy.sh "$(cat .roll-previous)"
```

This checks out and starts the earlier version. Its image is usually still cached. The data stays as it is. To also return the data to an earlier state, restore a snapshot, as described below.

A version with an older schema cannot open an upgraded database. Rolling back across a migration fails its healthcheck, and the script starts the current version again, so the site stays up. Going back to the older schema means restoring the snapshot taken before the upgrade by hand; changes made since then are lost.

## Backups and restore

`scripts/backup.sh` copies the database with the SQLite backup API, checks it, then hard-links the sheets into the same snapshot. Taking the database first means every roll in the copy finds its sheet. It runs before every deployment and daily from the timer, and keeps snapshots for 30 days (`ROLL_BACKUP_DAYS`). Snapshots on the same disk do not survive its loss. Until the off-site backup in `the-hub-infra` exists, copy them from your computer now and then: `rsync -a the-hub:/srv/backups/roll/ ~/roll-backups/`.

To restore:

```sh
cd /home/katrin/projects/roll
scripts/restore.sh /srv/backups/roll/<UTC time>
```

The script checks the snapshot, stops the container, moves the current data aside to `/srv/data/roll.before-restore-<time>`, copies the snapshot in, starts the container and waits for `/health`. Delete the set-aside folder once the catalog looks right.

## Logs and health

- `docker compose logs -f roll`: requests and errors. Logs rotate at 3 × 10 MB and carry the `com.katrin.logs.app=roll` label for Alloy.
- `docker compose ps` shows the healthcheck. From the host: `curl -H 'Host: roll.finpipe.net' http://127.0.0.1:8020/health`.
- `https://roll.finpipe.net/health` answers without a password, for Uptime Kuma; it shows only `{"status": "ok"}`.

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
