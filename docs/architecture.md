# Architecture

Metadata lives in one SQLite database per archive. Scans and contact sheets stay ordinary files. The main questions are: what is stored in the database, which folders a command touches, and what can be repaired automatically.

## File Map

| Layer | Path | Purpose |
|---|---|---|
| Global config | `~/.config/roll/config.toml` | archive list, CLI language |
| Database | `<archive>/.roll/roll.db` | rolls, stock, dictionaries, unfinished folder moves |
| Lock | `<archive>/.roll/archive.lock` | serializes folder operations |
| Temporary data | `<archive>/.roll/tmp/` | scans being copied |
| Backups | `<archive>/.roll/backups/` | copies made by `rl backup` |
| Scans | `<archive>/YYYY/MM-DD/` | one roll's scans and `contact-sheet.jpg` |

```
~/.config/roll/config.toml
        │
        ▼
~/Pictures/plenka/
├── .roll/
│   ├── roll.db
│   ├── archive.lock
│   ├── tmp/
│   └── backups/
└── 2026/
    └── 07-03/
        ├── 01.jpg
        └── contact-sheet.jpg
```

`config.toml` is the only root config file. `lang` defaults to `EN` when missing or invalid. `archives` is a list, also for one archive. A config that cannot be read stops every command that needs it with the name of the file and the reason, and the file stays as it is.

```toml
lang = "EN"
archives = ["/path/to/archive"]
```

Every roll has a UUID. `scans_dir` is the roll folder relative to the archive, or empty until `rl scans` creates one. Stock is a list of positions: one film can have several positions with different comments. Films, cameras, features and keywords are dictionaries; a new value is stored together with the roll or stock position that uses it. A film is a name, an advertised ISO and a format. The ISO is stored as `iso_min` and `iso_max`, equal for a single value and both NULL when unknown. `app/workspace/films.py` checks them, keeps the list of formats and builds the key, from all of them, and the label that rolls and stock show, such as `Kodak Portra · ISO 400 · 120` or `LomoChrome Metropolis · ISO 100–400 · 35mm`. `rolls.correct_film` refuses to turn a film into another saved one unless the request names that film in `merge`: `POST /api/films/edit` answers 409 with its label, and the page asks. `exposure_index` is what the photographer chose for a roll: optional, and no part of the film, the contact sheet or the folder name. Films from before schema 2 have no ISO or format. `app/workspace/equipment.py` keeps the equipment of schemas 3 and 4: a camera's lens type and mount, lenses with the label `Helios-44-2 · 58mm · f/2`, which the web only displays differently, adapters between two mounts, and which lenses fit a camera directly or through an adapter. A lens or camera linked to a camera without a mount shares a new mount named after that camera, so the web forms need no mount names. A roll can name several lenses. Design: [design-equipment.md](design-equipment.md).

The schema is versioned with `PRAGMA user_version` and the files `app/workspace/schema/NNNN_*.sql`. A new archive runs them all. `db.connect` upgrades an older database: it copies it to `.roll/backups/roll-<time>-v<old>.db`, then applies each pending file in its own `BEGIN IMMEDIATE` transaction that checks the version again, so a second process or a second run changes nothing. A database newer than the code is refused. There are no down migrations: going back means a backup. Every command, `rl web` and `rl serve` upgrade when they open the archive.

Every archive command checks the archive first. A TOML archive from an earlier version stops with a hint to run `rl migrate`. A folder without a database stops with a hint to run `rl init`. Old `roll.toml`, `stock.toml`, `vocabulary/*.txt` and `.roll/config.toml` files are never read or written after the migration. Migration, scans folders, recovery and backups — see [docs/storage.md](storage.md). Data model and locking — see [docs/design-sqlite-storage.md](design-sqlite-storage.md).

## Contact sheet generation

The archive CLI checks sheets before dispatching archive commands and on bare `rl`. Setup, config, update and version commands skip this step. The table describes command-specific writes. Even a read-only lookup can refresh a derived JPEG during startup.

- `app/archive/sheet_cli.py` resolves configured archives and handles localized output.
- `app/archive/sheet_watch.py` reads the linked folders from the database on every pass and polls them. Startup and continuous watching share the same checks, including changes made offline.
- `app/workspace/sheets.py` reads the roll's status, date, film and camera from the database, sorts scans, renders one thumbnail at a time and publishes the sheet. Pass a `Settings` instance to `sync_sheets` to change columns, cell size, gap or JPEG quality.

The JPEG comment stores a versioned SHA-256 signature of the settings, displayed title, relative paths and file stats (size, modification and change times in nanoseconds, inode). This avoids rereading every scan on startup. Filesystems that preserve all these values on edits may require `--force`. A non-blocking POSIX directory lock serializes writers. The service checks the snapshot again before replacing the JPEG with a temporary file from the same directory.

## Local web interface

`rl web` uses the current configured archive or falls back to the first one. Uvicorn listens on an ephemeral IPv4 loopback port. FastAPI serves the packaged HTML, CSS and vanilla JavaScript from `web/static`. `upload.js` is the area where both modes choose scans, `choice.js` the choice between a new film and one from the Fridge. In server mode `sheet.js` draws contact sheets in the browser and starts `static/tiff.js` as a Web Worker for TIFF scans; the same file runs in Node for `tests/unit/test_tiff_decoder.py`. System fonts and local assets keep the viewer offline.

`web/server.py` handles the picker, validation of the host and request origin, and a single pending preview ticket. The browser requests sheets and edits tags by roll UUID. The server finds files through the roll's `scans_dir` and skips symbolic links. There is no generic file download route. Writes require the local origin and a custom request header. Any process running as the user is trusted. A busy archive lock answers 409. A field that the request model does not know answers 422: a page sends only what its route takes.

The Fridge and roll pages call the same services as the CLI: `stock.add`, `stock.restock`, `stock.set_quantity` and `stock.set_comment` for the Fridge, `rolls.load_from_stock` and `rolls.create` for new rolls, `rolls.update`, `rolls.set_status` and `scans.attach` for a roll. A used-up position or a changed quantity answers 409, and the page reloads the Fridge.

A page gives each roll it creates a `request_id` and sends the same one when it repeats the request. `rolls.new_id` builds the UUID of the roll from it: the first 24 characters are those of the request, the last 12 a digest of the address and the body. So the roll itself shows, inside the transaction, whether the request is a repeat, which gets the saved roll and reports no event, or another one with a used id, which gets 409 with `saved`, the ID of that roll. Nothing else is stored.

`web/web_rolls.py` describes rolls, saves roll edits in one transaction, refreshes the sheet after a change of its title, scans or status, and runs single-folder imports through the same services as the CLI: `scans.check_new` for the preview, `scans.import_new` for the import. A copied folder is staged in `.roll/tmp/`; the roll, its `scans_dir` and the planned move are written in one transaction before the folder is moved into place. `rl doctor --fix` finishes a move that a crash interrupted.

## Server mode

`rl serve --archive DIR --public-url URL [--port N]` runs the same app for remote browsers behind a reverse proxy, without opening a browser. `DIR` is the data folder: `auth.db` (`app/workspace/accounts.py`, its own schema files in `accounts_schema/`, copied to `backups/auth-<time>-v<old>.db` before an upgrade) and a catalog per user in `users/<user id>/`. Users sign in with Telegram (`web/auth.py` with `hub_kit.auth.telegram` from [hub-kit](https://github.com/katrinio/hub-kit), the `server` extra); the sessions are rows of `auth.db` with the time limits of `hub_kit.auth.sessions`; the middleware resolves the session to the user's catalog for every request, and the routes receive it as a dependency, so services never see more than one catalog. `web/admin.py` is the admin API for cockpit, with a bearer token instead of a session. `web/analytics.py` sends named events of users who agreed to PostHog, and only the routes of server mode call it: [analytics.md](analytics.md). Host and origin checks use the public URL. Routes that take a server path or read scans are not registered, and `scans_dir` is never read. `app/workspace/server_catalog.py` stores contact sheets made in the browser as `.roll/sheets/<uuid>.jpg`, recovers interrupted saves at startup and builds the catalog folder for `rl publish`. `web/logs.py` sends all logs to stdout as JSON through `hub_kit.logs`; only `rl serve` imports it. Core reports through `logging` and never prints: for every other command, `helpers/output.py` shows the upgrade of a database on stderr in the language of the CLI. Deployment and the list of log records: [deployment.md](deployment.md).

## Command Effects

| Command | Reads | Writes | Auto-fix | Scope |
|---|---|---|---|---|
| `rl --version` | package metadata, git tag | no | no | meta |
| `rl init` | filesystem | global config, `roll.db` | no | setup |
| `rl migrate [--dry-run]` | TOML files of an old archive | `roll.db` (not with `--dry-run`) | no | setup |
| `rl config` | global config | no | no | config |
| `rl config lang` | global config | global config | yes, with `rl doctor --fix` | config |
| `rl update` | no | no | no | meta |
| `rl stock add` | database | stock | no | stock |
| `rl stock list` | database | no | no | read-only |
| `rl load` | database | stock, roll | no | roll creation |
| `rl load --manual` | database | roll | no | roll creation |
| `rl stock process` / `rl stock archive` | database | roll status | no | roll status |
| `rl stock failed` / `rl stock restore` | database | roll status or stock | no | roll status |
| `rl batch process` | database | roll status | no | roll status |
| `rl features add` / `rl tags add` | database | roll, dictionary | no | roll editing |
| `rl batch` | database | rolls, dictionaries | no | batch update |
| `rl scans [PATH]` | database, scans in `PATH` | roll folder, copied scans, `scans_dir`, contact sheet, roll status | no | scans |
| `rl sheet [ROLL] [--force] [--watch]` | config, database, scans | contact-sheet.jpg | yes | processing and archived rolls |
| `rl web` | database, selected scans | stock, roll, tags, copied scans, contact sheet | on confirmation | local browser |
| `rl publish TARGET` | database, contact sheets | a new folder with `.roll/roll.db` and `.roll/sheets/` | no | moving the catalog to a server |
| `rl serve` | `auth.db`, the signed-in user's catalog and sheets | users, stock, roll, tags, `.roll/sheets/<uuid>.jpg` | finishes interrupted sheet saves and catalog moves at startup | web catalog on a server |
| `rl search` / `rl scan` / `rl status` / `rl stats` / `rl vocab` | database, archive folders | no | no | read-only |
| `rl doctor` | global config, database, archive folders | no | yes with `--fix` | integrity |
| `rl normalize` | database, roll folders | roll folders, `scans_dir` | yes | normalization |
| `rl normalize --photos` | unlinked photo folders in current archive | archive folders | yes | photo import |
| `rl backup` | database | `.roll/backups/` | no | copies |
| `rl export [DIR]` | database | new export folder | no | copies |
| `rl import DIR` | export folder | empty database | no | copies |

These scopes are deliberate:

- `rl tags add` and `rl features add` update one roll at a time;
- `rl batch` is the bulk editor;
- `rl search` shares the same filter language as `rl batch`, but never edits records;
- `rl normalize` is for structural cleanup and normalization;
- `rl doctor` is for diagnostics and safe repair.

## Lifecycle

```
          rl load         rl stock process        rl stock archive
[ available ] ──▶ [ loaded ] ◀──▶ [ processing ] ◀──▶ [ archived ]
      ▲               ▲                 ▲                  ▲
      └───────────────┴──── rl stock failed / restore ─────┘
                              [ failed ]
```

`app/workspace/statuses.py` holds the one table of transitions. The server sends the moves allowed for each film as `next`, so neither the page nor the CLI repeats the rules. Meaning of each stage: [reference.md](reference.md#status).

- **Data.** Available and failed stock are rows of `stock`; the rest is `rolls.status`. `failed_from` is the stage a roll failed at, NULL when it is unknown, and `failed_comment` says what happened. Both exist only while the film is failed. Loading creates a loaded roll from one film of a position. `rl serve` can create an archived one, `POST /api/stock/{id}/import`, only in the transaction that saves its contact sheet; the table of transitions has no such step.
- **Changing.** `rolls.set_status` checks the table and, with `expected`, the status the user saw; the web answers 409 when it has changed meanwhile. One stage back is made in the web or with `rl batch --set-status`. `stock.fail` and `stock.restore` move one film between positions.
- **Contact sheets.** `rolls.finish` takes a roll to `archived` through every stage in between, in one transaction. It is called only for a sheet the user asked for: an upload, **Add scans**, **Build contact sheet** or `rl scans PATH`, and only when that sheet is complete and current. An upload may carry `seen`, the status, date, film and camera the page showed: if the roll is different now, the answer is 409 and nothing changes, unless the roll holds exactly this sheet already.

## Scenarios

### First setup

```bash
rl init ~/Pictures/plenka
rl config lang EN
```

### Archive from an earlier version

```bash
rl init ~/Pictures/plenka
rl migrate --dry-run
rl migrate
```

### Film workflow

```bash
rl stock add
rl load
rl stock process
rl scans ~/Desktop/card   # builds the sheet and archives the roll
```

### Later lookup

```bash
rl search kir balcony
rl status
rl stats --verbose
```

### Integrity pass

```bash
rl doctor
rl doctor --fix
```

## Code Layout

| Path | Area |
|---|---|
| `filesystem.py` | archive tree and file discovery |
| `app/workspace/` | Core: database, lock, services for rolls, stock, dictionaries and scans folders, contact sheets, server catalog, migration |
| `web/` | web interface, server and local |
| `app/config.py` | global config of the CLI |
| `app/flows/` | interactive flows |
| `app/archive/` | search, stats, batch, selection, normalization |
| `app/diagnostics/` | doctor |
| `messages/` | localized user-facing text |

Core imports neither the web nor the CLI, and these two do not import each other. `tests/unit/test_borders.py` checks this by reading the import statements. It does not see dynamic imports (`importlib.import_module`, `__import__`) or code run in another process: do not use them to cross a border. Reasons: [design-web-first.md](design-web-first.md).

## Domain Components

Core has six components by business responsibility. They are a map of the modules in `app/workspace/`, not packages: one repository, one deployment, and no module moves because of them. Use the map to find the owner of a rule and the place of a new operation.

| Component | Responsibility | Owns | Modules |
|---|---|---|---|
| **Film Stock** | what a film is, and how much unused film there is | `films`, `stock` | `films.py`, `stock.py` |
| **Equipment** | cameras, lenses, adapters, mounts and what fits what | `cameras`, `lenses`, `adapters`, `mounts` | `equipment.py` |
| **Rolls** | one exposed film, its metadata and lifecycle | `rolls`, `roll_keywords`, `roll_features`, `roll_lenses`, `keywords`, `features` | `rolls.py`, `statuses.py` |
| **Scans & Sheets** | scan folders and contact sheets, local and on the server | `fs_moves`, the value of `rolls.scans_dir`, roll folders, sheet files | `scans.py`, `sheets.py`, `server_catalog.py` except `publish` |
| **Portability** | creating a catalog, moving it between formats and places, copies | the export format | `archive_db.py`, `legacy.py`, `server_catalog.publish` |
| **Accounts** | users, sessions, invitations, registration, consent to analytics | all of `auth.db` | `accounts.py` |

"Archive" is not a component name: it already means a section of the web, the folder on disk and the CLI package `app/archive/`.

**Settings.** A setting of a catalog is stored in its `roll.db`. There is none yet. Settings of an account are a separate question, not decided here. The table `settings` of `auth.db` is neither: it holds the registration mode of the server.

### Dependencies

```
Accounts ──▶ Portability ──▶ Scans & Sheets ──▶ Rolls ──┬──▶ Film Stock
                                                        └──▶ Equipment
```

A component may use any component to its right, never one to its left. Film Stock and Equipment do not use each other. Accounts needs Portability only to create the catalog of a new user.

- **Writing.** A component changes the data of another one through its functions, not with its own SQL.
- **Reading.** A query may join the tables of components to the right: a roll is read together with its film, camera and lenses.
- **Foreign keys** may point across components. They are the last guard of a link, after the check with a clear message.

What does not follow these rules today is listed in [Observations](#observations).

### Invariants

| Component | What always holds |
|---|---|
| **Film Stock** | A new film has a name, an ISO and a format; only films from older data may miss a part. Available film has one position per film and note, failed film one per film, note and reason. A quantity is above zero, and the ID of a used-up position never comes back. |
| **Equipment** | Equipment that a roll uses is not deleted. Linking a lens or another camera to a fixed-lens camera is refused. An adapter joins two different mounts. What fits is computed, never stored, and never blocks a save. |
| **Rolls** | Once a roll exists, its status changes only along the table in `statuses.py`. `failed_from` and `failed_comment` exist only while the roll is failed. A request repeated with the same `request_id` creates one roll. |
| **Scans & Sheets** | A scan is never overwritten. One folder belongs to one roll. Building a local sheet archives its roll only when the user asked for it and the sheet is complete and current. |
| **Portability** | Import fills only an empty database, and is compared with its source before the commit. Old TOML files are never changed. Unknown fields survive in `extra`. |
| **Accounts** | Only an approved, enabled user has sessions; disabling ends them. Codes and tokens are stored only as digests. |

### Operations across components

1. **Place.** An operation lives in the leftmost component that takes part. Loading from stock changes stock and rolls, so it is in Rolls.
2. **Transaction.** It opens `db.transaction(conn)` and passes the same `conn` on. The functions it calls open their own, which nest as savepoints, so everything is saved or nothing.
3. **Stale pages.** What the user saw (`expected`, `everywhere`, `merge`) is compared inside that transaction.
4. **Files.** A file cannot join a transaction. Write it under a temporary name, commit, then move it into place, so that a later start or `rl doctor --fix` can finish or undo the step. Operations on scan folders also take `archive_lock`.
5. **Direction.** A component that needs a step of one to its left gets it as a function: `server_catalog.store(conn, root, data, apply)`.
6. **Two databases.** `auth.db` and `roll.db` never change together atomically. Order the steps so that repeating them is safe.

| Operation | Function | How it stays whole |
|---|---|---|
| Load a film from stock | `rolls.load_from_stock` | one transaction |
| Correct a film or join two | `rolls.correct_film` | one transaction for stock, rolls and the film |
| Import a roll with its sheet on the server | `server_catalog.store` | the sheet waits as `.jpg.new`; `server_catalog.recover` finishes it at startup |
| Import scans locally | `scans.import_new` | for a copied folder, the roll and the planned move in one transaction, then the move; `rl doctor --fix` finishes it |
| Add scans and build the sheet | `scans.attach`, then `sheets.finish` | separate steps on purpose: the scans stay when the sheet cannot be built, and the status does not change |
| Delete a roll on the server | `server_catalog.deleting` | the sheet waits as `.deleting` until the commit |
| Open the catalog of a user | `accounts.archive` | a failed step is repeated at the next request |

### Mechanisms and shared responsibilities

These are not components. A mechanism knows how, not why, and holds no rule about film, rolls or people.

| Mechanism | What it does |
|---|---|
| `db.py` | connections, transactions, schema versions, copies of a database |
| `lock.py` | one folder operation at a time |
| `dictionaries.py` | named values: cleaning, comparing, finding, creating |
| `filesystem.py` | where folders and sheets are |
| `messages/`, `version.py` | texts in two languages, the version |

| Shared responsibility | Where | Note |
|---|---|---|
| Access | `web/auth.py`, the middleware of `web/server.py` | turns a session into one catalog; the rules about users are in Accounts |
| Input and errors | `web/server.py`, `app/flows/`, `helpers/` | translate requests, prompts and refusals; the rule itself is in Core |
| Product analytics | `web/analytics.py` | sent after a change is saved; the consent is in Accounts |
| Logs | `web/logs.py`, `logging` in Core | Core reports, the interface decides where it goes |
| Diagnostics | `app/diagnostics/` | reads several components, repairs through their functions |
| Search and statistics | `app/archive/`, `web/static/` | read only, so they have no owner in Core |

### Observations

Known places that do not follow the map, recorded on 2 January 2027. They are not defects that a user sees, and none is planned work. Look here before changing the code around them; fix one only in a task of its own.

**Dependencies in the wrong direction**

- `dictionaries` treats films as a special case and imports `films`, which is built on it. It also knows that keywords are upper case, and its `REFERENCES` names the tables of several components.
- `db.upgrade` calls `equipment.normalize_lenses` and `statuses.from_processed` for migrations 4 and 5. The rule for changing such code is in [AGENTS.md](../AGENTS.md#data-integrity).
- `equipment.delete` counts rows of `rolls` and `roll_lenses` to name the number of rolls in its refusal.
- `server_catalog.publish` belongs to Portability but is in a module of Scans & Sheets. Only it makes that module use `stock`.

**Writing past the owner**

- `rolls.create` and `rolls.update` create a camera through `dictionaries.ensure`, not through `equipment`.
- `rolls.correct_film` deletes the joined film with its own SQL.
- `scans` writes `rolls.scans_dir` directly: the column is in Rolls, its meaning in Scans & Sheets.
- `scans.recover` also deletes `roll.db.tmp`, which an interrupted `archive_db` leaves.

**Rules outside Core**

- `POST /api/lenses` joins `camera_mount` and `ensure_lens` itself; for an edit `equipment.update_lens` does the same in Core.
- The checks for a stale page are in the routes that upload a sheet (`seen`) and delete a roll (`revision`).
- `web_rolls.edit_roll` decides how tags changed in two places are joined.
- After a change of date, film, camera or status the web code of each edit has to call `refresh_sheet` for `rl web` itself.
- `archive.js` repeats how an ISO is read and how film labels are compared (`isoText`, `foldFilm`).

**Disputed borders**

- The lifecycle covers two components. `available` is in the table of `statuses.py`, but `stock.fail` and `stock.restore` do not read it.
- A camera is equipment and also a plain dictionary value that a roll form can create.
- Film Stock holds both the kinds of film and their quantities. Rolls needs the first even when it does not touch the second.

`dictionaries.merge` has no caller outside the tests: [#103](https://github.com/katrinio/roll/issues/103).

## Principles

- the archive is self-contained;
- user edits only what the filesystem cannot infer;
- normalization and doctor fixes build a plan before changing anything;
- `doctor` reports issues first and lists safe fixes in a separate block;
- dictionaries grow automatically and can be exported as plain text;
- dev-facing diagnostics and the web stay in English; only the user-facing CLI is localized;
- English is the default UI language.

Quick start — see [docs/getting-started.md](getting-started.md). Environment setup and CI — see [docs/development.md](development.md). Terms and exact command behavior — see [docs/reference.md](reference.md).
Editing flows — see [docs/editing.md](editing.md).
