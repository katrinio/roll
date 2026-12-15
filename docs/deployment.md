# Deployment

`rl serve` runs the web catalog on a server: one SQLite database and the contact sheets, no scans. Originals, their folders and names stay on your computer. The browser reads a folder of JPEG scans, draws the contact sheet and sends only that JPEG with the metadata.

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
- **Import scans** and **Add contact sheet** on a roll page draw the sheet in the browser with the layout of `rl sheet`. Only `.jpg` and `.jpeg` are read; TIFF is not supported yet. Unreadable scans are left out and listed.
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

If the new version does not answer `/health` within a minute, the script starts the version that ran before and fails with an error. The database is not touched by this, so no data is lost. Roll never changes the schema of an existing server database. A release that needs a newer schema fails its healthcheck and is rolled back the same way. No command upgrades an existing database yet, so such a release needs one before it can be deployed.

## Rollback

Run **🚀 Deploy Roll** by hand with the earlier tag. On the VPS you can also run:

```sh
scripts/deploy.sh "$(cat .roll-previous)"
```

This checks out and starts the earlier version. Its image is usually still cached. The data stays as it is. To also return the data to an earlier state, restore a snapshot, as described below.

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
