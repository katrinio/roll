# Multi-user server design

`rl serve` gets several users. Each signs in with Telegram and has a private catalog. Access is managed from cockpit, a separate private admin app, through an admin API. The CLI and `rl web` stay single-user and do not change.

Status: agreed. Steps 1–3 are implemented; the removal of Basic auth follows the deployment.

## Requirements

- Server mode requires a Telegram login: OpenID Connect with PKCE, as in postbox.
- Every user has an isolated archive. One user never reads another user's rolls or sheets.
- Registration modes `open`, `invite` and `closed`, with the meaning postbox gives them (below).
- A disabled user loses access on the next request.
- Cockpit manages the mode, invitations and users through `/admin-api`, which is closed to the internet.
- The existing catalog becomes the owner's archive without losing data.
- No external assets in the browser. Login is a redirect, not the Telegram widget script.

## Layout

```
<data>/
├── auth.db                       users, sessions, invitations, settings
├── backups/                      auth.db before each upgrade
├── .roll/                        the single catalog of earlier versions, until the owner adopts it
└── users/<user uuid>/.roll/      roll.db and sheets/: an ordinary server catalog
```

The services keep taking an archive path. Server mode resolves it per request from the session instead of `create_app(root)`. Local mode keeps a fixed root.

```mermaid
flowchart LR
  B[Browser] -->|/login, callback| S[rl serve]
  S -->|code + PKCE| T[oauth.telegram.org]
  C[cockpit] -->|hub network, Bearer token| S
  S --> A[(auth.db)]
  S --> U[(users/&lt;id&gt;/.roll)]
```

## Data model

`auth.db` uses the same `PRAGMA user_version` runner as `roll.db`, with its own files in `app/workspace/accounts_schema/`. An older one is copied to `<data>/backups` before its upgrade, a newer one is refused. Code: `app/workspace/accounts.py`.

| Table | Fields | Rules |
|---|---|---|
| `users` | `id`, `telegram_sub`, `telegram_id`, `name`, `username`, `created_at`, `approved_at`, `disabled_at`, `analytics_consent`, `analytics_consent_at`, `analytics_id` | `id` is a UUID and names the archive folder, so it is never reused. `telegram_sub` and `telegram_id` are unique. Active means approved and not disabled. The last three belong to [analytics](analytics.md). |
| `invitations` | `digest`, `expires_at` | SHA-256 of the code only. One day, one use. Expired rows are deleted when a new code is issued. |
| `settings` | `registration` | One row: `open`, `invite` or `closed`; `invite` by default. |

Times use the format of `db.now()`, so expiry and the daily limit compare strings.

## Registration

The mode, the code, the new user and the limit count are handled in one `BEGIN IMMEDIATE` transaction, so parallel logins cannot exceed a limit or spend a code without creating a user.

| Mode | New user | Approval |
|---|---|---|
| `open` | anyone with Telegram | within the total limit and the daily limit |
| `invite` | needs a valid code; codes work only in this mode | within the total limit |
| `closed` | refused | none |

- Limits come from the environment, as in postbox: total 5, daily 3 by default.
- **Over a limit the user is kept as pending, not refused.** Roll keeps the row so cockpit has someone to approve, and the code is spent. postbox does the same since its admin API.
- A pending user who signs in again is approved if the limits allow it and the mode lets them in: `open`, or `invite` with a valid code. A user is found by `telegram_sub` or `telegram_id`, so a new OIDC client does not lock anyone out.
- The owner (`ROLL_OWNER_TELEGRAM_ID`) is approved in every mode and over the limits. An approval from cockpit also ignores the mode and the limits.

## Session and requests

- Every cookie is `__Host-…` over HTTPS, so a site on another subdomain cannot set it: `__Host-roll_session`, and for ten minutes of a sign-in `__Host-roll_login` and `__Host-roll_invite`. Over local HTTP the names have no prefix. `auth.read_cookie` takes the exact name only. Do not use `request.cookies` for them: it also accepts a name after bytes like `\xa0`, which a browser lets any subdomain set.
- Cookie `__Host-roll_session`: a random token; `sessions` holds its SHA-256. It is HttpOnly, Secure and SameSite=Lax. A session ends after 14 days without a request and 30 days after the sign-in. The rules and their reasons are in the [design of sessions](https://github.com/katrinio/hub-kit/blob/main/docs/design-sessions.md) in hub-kit.
- Every request loads the session and its user and checks that the user is active. A disable also deletes the sessions, so enabling the user brings none back.
- `ensure_archive(user)` runs at login, on requests and at startup. For the owner, while `<data>/.roll` exists and their folder does not, it renames the legacy catalog into `users/<id>/.roll`. Otherwise it creates an empty archive with `archive_db.create_archive`. A failed rename is retried; it is never covered by a new empty archive.
- Telegram's redirect and an invite link opened from a messenger arrive as cross-site navigations. In server mode the middleware allows GET navigations to `/`, `/login`, `/invite/<code>` and the callback. API routes keep the same-origin, `Origin` and `X-Roll` checks.
- `/health` needs no session and does not depend on `<data>/.roll`.

## Admin API

The same contract in every project that cockpit manages. `Authorization: Bearer $ROLL_ADMIN_TOKEN`, compared in constant time. Without the variable the API answers 404. nginx answers 404 to `/admin-api/` from outside; cockpit calls the container over the Docker network `hub` with the public `Host`.

| Method | Effect |
|---|---|
| `GET /admin-api/settings` | `{registration, analytics_enabled}`; `analytics_enabled` is false when the server collects nothing |
| `PUT /admin-api/settings` | change the mode |
| `POST /admin-api/invitations` | `{url, expires_at}`, shown once |
| `GET /admin-api/users` | `[{id, name, username, telegram_id, email, created_at, approved_at, disabled_at, analytics}]`; roll has no email, so it is `null` |
| `POST /admin-api/users/{id}/approve`, `/disable`, `/enable` | manage access |

`analytics` is read-only: `excluded` for the owner, `ROLL_ANALYTICS_EXCLUDE` and accounts without a Telegram ID, otherwise the user's answer: `on`, `off` or `ask` (not answered yet). It does not depend on `analytics_enabled`. The PostHog key, `analytics_id` and the time of the consent are never in the answer.

## Migration and recovery

- At startup: upgrade `auth.db`, finish an interrupted adoption, then `db.connect` and `server_catalog.recover` for every `users/*/`.
- The adoption commits the user first and renames second. A crash in between is finished by `ensure_archive`. Renaming first would orphan the catalog.
- `scripts/backup.sh` and `restore.sh` copy `auth.db` and every user catalog in the same layout. The schema check of `deploy.sh` covers every database.
- This release is one-way. An older version cannot read the new layout, so a rollback after the owner's first login restores the snapshot taken before the deployment.

## Decisions

| Decision | Reason | Rejected |
|---|---|---|
| A SQLite archive per user | Isolation by construction; services, CLI and `rl publish` do not change | One database with `user_id`: a missed `WHERE` leaks data |
| SQLite, not PostgreSQL | The archive stays local-first and self-contained | Two storage dialects or a server-only CLI |
| The existing schema runner | Already versioned, backed up and race-safe | Alembic and SQLAlchemy |
| OIDC redirect | No external script; the CSP stays | Telegram Login Widget |
| A table of sessions, and a check of the user on every request | A sign-out and a disable work at once and for good ([#64](https://github.com/katrinio/roll/issues/64)) | A signed token for 365 days, as it was at first: the server could not end it |
| Users live in each project; cockpit calls an admin API | A project works when cockpit is down; one source of truth per project | A central login service |
| Copy the OIDC code from postbox | The stacks differ (async ORM vs `sqlite3`) | A shared library before a third project needs it |

## Plan

1. **Accounts store** — done: `accounts.py`, `accounts_schema/0001_init.sql`, `tests/unit/test_accounts.py`.
2. **Login and per-user archives** — done. In `rl serve`: Telegram OIDC, the session, `ensure_archive` with the adoption, the navigation rule, `login.html`, multi-archive scripts, environment in `compose.yml`. Deploy with Basic auth still on. *Accept:* two users never see each other's rolls; a disabled user gets 401 on the next request; an interrupted adoption finishes at startup; backup and restore round-trip.
3. **Admin API** — done: `roll/web/admin.py`, the `hub` network in `compose.yml`, secrets from Infisical through `scripts/compose.sh`. *Accept:* contract tests pass; `/admin-api/` from outside is 404.
4. **Remove Basic auth** in `the-hub-infra`.

Every step updates `architecture.md`, `deployment.md`, `storage.md` and `reference.md` where it changes them. Automatic deploys from `main` mean the new environment must be on the VPS before step 2 merges.

## Open questions

- None. Decided: `pyjwt[crypto]` and `httpx` are the `server` extra, installed by the Dockerfile and by `.[dev]`; the CLI and Homebrew do without them. `roll.web.auth` is imported only in server mode.
