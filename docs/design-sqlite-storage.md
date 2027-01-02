# Design: SQLite storage

Status: PR 1 implemented (data layer, migration, CLI and web parity). PR 2 (full roll lifecycle in the web) is planned. User guide: [storage.md](storage.md). Schema 5 later replaced `processed` with `processing` and `archived`: [architecture.md](architecture.md#lifecycle) describes the current lifecycle. Replaces TOML metadata with one SQLite database per archive. Scans and contact sheets stay files.

## Scope

- `<archive>/.roll/roll.db` is the only source of metadata. Paths inside the archive are stored relative to its root, so the archive stays portable.
- Every roll has an immutable UUID. A roll can exist without a scans folder.
- Normalized dictionaries: `films`, `cameras`, `keywords`, `features`. Custom values are allowed and created on demand. Values can be renamed and merged without losing links.
- Stock is a list of positions. One film can have several positions with an optional `comment`.
- CLI and web share one services layer. Rules for validation, status transitions and stock changes exist once.
- Existing TOML files stay in place as a migration archive. The application no longer reads or writes them.
- Global and workspace config stay TOML. Sync and cloud stay out of scope. One computer opens an archive at a time; CLI and web on that computer run in parallel.
- Delivery: PR 1 replaces storage and keeps current features. PR 2 adds the full roll lifecycle to the web interface.

## Layers

```mermaid
flowchart TB
  CLI["CLI flows"] --> SVC
  WEB["Web API"] --> SVC
  subgraph SVC["Services in app/workspace: functions over sqlite3.Connection"]
    R[rolls] --- S[stock] --- D[dictionaries] --- C[scans]
    M["legacy: migrate, export, import"]
  end
  SVC --> DB[("roll.db")]
  C --> LOCK["archive.lock"]
  C --> DISK[("YYYY/MM-DD scans, sheets")]
```

- Services hold all rules. CLI and web handle prompts and HTTP only. No ORM, no repository classes.
- Each operation opens its own connection. `connect()` never creates a database; only `rl init` and `rl migrate` do.
- `roll_store.py`, `stock_store.py` and the text `Dictionary` are removed once callers move to services.

## Data model

```mermaid
erDiagram
  films ||--o{ stock : ""
  films ||--o{ rolls : ""
  cameras ||--o{ rolls : ""
  rolls ||--o{ roll_keywords : ""
  keywords ||--o{ roll_keywords : ""
  rolls ||--o{ roll_features : ""
  features ||--o{ roll_features : ""
  rolls ||--o| fs_moves : "unfinished folder move"
```

| Table | Columns and constraints |
|---|---|
| `films`, `cameras`, `keywords`, `features` | `id` PK; `name` NOT NULL (display value, keywords upper case); `key` NOT NULL UNIQUE (NFC, collapsed spaces, `casefold`, computed in Python because `NOCASE` is ASCII only) |
| `stock` | `id` PK AUTOINCREMENT, never reused; `film_id` FK RESTRICT; `quantity` CHECK > 0; `comment` NULL. A position that reaches 0 is deleted. `rl load` asks again when the chosen position was used up meanwhile |
| `rolls` | `id` TEXT PK (UUID4); `name` NULL; `status` CHECK IN (`loaded`, `processed`, `failed`); `film_id`, `camera_id` FK RESTRICT; `loaded_at` ISO date, CHECK `date(x) = x`; `original_source`, `digital_copy`, `original_status` DEFAULT `'unknown'`; `comment` NULL; `scans_dir` NULL UNIQUE; `extra` TEXT DEFAULT `''`; `created_at`, `updated_at` |
| `roll_keywords`, `roll_features` | PK `(roll_id, term_id)`, roll CASCADE, term RESTRICT, WITHOUT ROWID |
| `fs_moves` | `roll_id` PK FK CASCADE; `src`, `dst` NOT NULL; `src_empty` CHECK IN (0, 1); `started_at` |

- Indexes: `rolls(loaded_at)`, `rolls(film_id)`, `rolls(camera_id)`, `stock(film_id)` and the reverse side of both link tables.
- `extra` keeps unknown top-level TOML keys as TOML text, so dates, floats and nested tables keep their types. Writes check that parsing `extra` returns the original values.
- Tags and features are listed alphabetically. Their original order is not kept.
- Schema version: `PRAGMA user_version` plus numbered `schema/NNNN_*.sql` files, forward only. `db.connect` applies pending files after a copy to `.roll/backups`, each in a `BEGIN IMMEDIATE` transaction that checks the version again.
- `0002_film_attributes.sql` adds `films.iso` (INTEGER NULL, CHECK > 0) and `films.format` (TEXT NULL). The list of formats lives in `films.FORMATS`, so a new format needs no schema change. The film `key` becomes `key(name) U+001F iso U+001F format`; existing films get two empty parts and NULL ISO and format, so UUIDs, links, stock and sheets stay as they are.
- `0006_iso_range_and_ei.sql` replaces `films.iso` with `iso_min` and `iso_max` (both NULL, or both > 0 and `iso_min <= iso_max`) and adds `rolls.exposure_index` (INTEGER NULL, CHECK > 0). The ISO part of a film `key` is `200` for equal bounds, as before, and `100–400` for a range, so existing keys do not change.
- Every connection sets `foreign_keys=ON` and `busy_timeout=5000` and asks for WAL. If WAL is unavailable, the default journal stays.

## Roll lifecycle and stock

- `loaded → processed | failed`, and an explicit correction from `processed` or `failed` back to `loaded`. The correction changes neither stock nor files.
- Loading from stock is one `BEGIN IMMEDIATE` transaction: check the position, decrement or delete it, insert the roll. The roll takes the film and comment of the position; the comment can be changed. Creating a roll without stock skips the first two steps.
- Creating a roll never touches the filesystem. `scans_dir` stays `NULL` until a folder is created explicitly.

## Archive lock

`.roll/archive.lock`, held with `fcntl.flock(LOCK_EX)`. The file is never deleted. Each acquisition opens the file again, so web server threads also exclude each other. Waiting polls with `LOCK_NB` for about 30 seconds, then fails with a message (CLI exit 1, web 409). The kernel releases the lock when a process dies.

- **Exclusive for every folder operation:** `rl init`, `rl migrate`, `rl normalize` (applying the plan), `rl doctor --fix`, `scans.ensure_folder`, `scans.attach`. The lock is held from the first filesystem step to the last transaction.
- **No archive lock:** metadata edits, tags, stock, status changes, listing, `rl sheet` (it has its own directory lock), `rl backup`. SQLite serializes these writes, so CLI and web can edit metadata in parallel.
- Folder operations never run in parallel. Two requests for one roll cannot both pass validation, share a temporary file or assign two folders.
- Because every holder is exclusive, whoever holds the lock knows that no other folder operation is running. Any leftover temporary file or `fs_moves` row belongs to a dead process.
- Processes that do not take the lock, such as manual changes in Finder, are not protected. `rl doctor` reports their effects.

## Folder operations

All temporary data lives in `.roll/tmp/`. Nothing temporary is written into roll folders or the archive root, so its origin is always known.

**Reserving a destination.** `os.mkdir(dst)` claims a name atomically. If the name exists, the next suffix is tried: `YYYY/MM-DD`, `MM-DD-2`, `MM-DD-3`. `UNIQUE(scans_dir)` backs this up in the database.

**`rl scans` without a path** (`scans.ensure_folder`): reserve the folder, then set `scans_dir`. If the process dies in between, an empty unlinked folder remains. Doctor reports it.

**`rl scans PATH`** (`scans.attach`) works for any status. Only direct children of `PATH` are used. The sheet is rebuilt afterwards for processed rolls only.

| Roll state | Behavior |
|---|---|
| `scans_dir` is `NULL` | A folder outside the archive is copied into `.roll/tmp/<uuid>/`, then moved into a reserved folder. An unlinked folder inside the archive is linked in place with one `UPDATE`. A set of scans identical to another roll's set is rejected |
| `scans_dir` is set, folder missing | Same, with the registered path as the destination |
| `scans_dir` is set, folder has scans | Files are added to the existing folder. Every name is checked first: same name with different content rejects the whole operation before copying; same name with identical content is skipped. Each file is copied into `.roll/tmp/` and then renamed into the folder. Nothing is overwritten or deleted. An interrupted run can simply be repeated |

**Moving a folder** (normalize, publishing a copy, restoring a missing folder):

1. Reserve `dst` with `os.mkdir`.
2. Transaction 1: write the final state (`scans_dir = dst`, plus the new roll for imports) and the row `fs_moves(src, dst, src_empty)`.
3. `os.rename(src, dst)`. POSIX replaces the empty reserved folder.
4. Transaction 2: delete the `fs_moves` row.

The database is written first and the move only ever goes forward. `finish_move` completes a row from the filesystem state alone. It runs after an operation's own failure, in `rl doctor --fix`, and before any folder operation on the same roll. All three run under the lock.

| `src` | `dst` | Meaning | Action |
|---|---|---|---|
| present | missing | reserved folder removed externally | rename, delete row |
| present | empty folder | rename not done yet | rename, delete row |
| present | not empty | ambiguous | keep row, report both paths |
| missing | not empty | rename done | delete row |
| missing | empty folder | `src_empty = 1`: an empty folder was moved | delete row |
| missing | empty folder | `src_empty = 0`: source lost | keep row, report data loss |
| missing | missing | both lost | keep row, report |

A roll with a kept row refuses new folder operations until the row is resolved.

`rl normalize` writes one row per folder. An interruption leaves at most one unfinished move, and a new run rebuilds the plan from the database.

**`rl doctor --fix` deletes only what the application provably created:** entries in `.roll/tmp/` that no `fs_moves` row references, and a leftover `.roll/roll.db.tmp`. Unlinked folders, empty or not, are reported and never deleted.

Doctor distinguishes:

| State | Level |
|---|---|
| `scans_dir` is `NULL` | info, counted |
| `scans_dir` set, folder missing | warning |
| Folder not linked to any roll | warning |
| Unfinished `fs_moves` row | error with paths |
| Legacy `roll.toml` files | info: kept as migration archive |

## Creating and migrating an archive

**Invariant.** `.roll/roll.db` exists only after an archive was created or migrated successfully.

**Legacy archive.** An archive is legacy when `roll.db` is missing and it has at least one legacy marker: `.roll/stock.toml`, `.roll/vocabulary/`, `.roll/config.toml`, or a `roll.toml` in any `YYYY/*` folder. The `.roll/` directory alone is not a marker: taking the lock creates it.

**Publishing under the lock.** `rl init` and `rl migrate` take the archive lock first. Under the lock they check `roll.db`, remove a leftover `roll.db.tmp`, build and verify the new database in `roll.db.tmp`, check `roll.db` again and publish with `os.replace`. A second process waits and then sees the result.

| Command | Archive state | Result |
|---|---|---|
| `rl init` | no `roll.db`, no legacy markers (including leftovers of a failed init) | creates the database |
| `rl init` | `roll.db` exists | "already initialized", no writes |
| `rl init` | legacy | refuses, points to `rl migrate` |
| `rl migrate` | legacy | migrates |
| `rl migrate` | `roll.db` exists | "already migrated", exit 0, no writes |
| `rl migrate` | no `roll.db`, not legacy | refuses, points to `rl init` |

Archive commands and `rl web` check the same state. Legacy archives get "run `rl migrate`"; archives without a database get the current "not initialized" error. `init`, `config`, `update`, `--version` and `migrate` skip the check. A database newer than the application is refused. An older one is upgraded after an automatic backup.

**Migration steps.**

1. Read `roll.toml`, `stock.toml` and the vocabulary files. They are never modified.
2. Normalize: ISO dates, also `YYYY.MM.DD`, `YYYY/MM/DD` and values with a time part; keywords upper case without duplicates; dictionary values merged by `key`, with the kept spelling in the report; unknown keys into `extra`; scalars of unexpected type converted to strings and reported.
3. Any error (unparsable TOML, missing film, camera or date, invalid status, unknown date format) blocks the real run. The user fixes the TOML and runs again.
4. Verify before publishing: roll count, stock quantity per film, every dictionary value including unused ones, `export(row)` equal to the normalized source for every roll, `foreign_key_check`, `integrity_check`.
5. `--dry-run` runs steps 1–4 in `roll.db.tmp` and always deletes it.
6. Rollback: delete `roll.db`. The TOML files are untouched, but changes made after the migration are lost; run `rl export` first. Editing TOML after migration is not supported.

Supported source: the TOML archive read by the current release. Older formats are reported as errors by the dry run.

## Export, import, backup

`rl export [DIR]`, default `.roll/export-<time>/`:

```
manifest.toml         format, application version, time, counts
rolls/<uuid>.toml     all roll fields, tags, features, scans_dir, extra keys
stock.toml            [[items]] film, quantity, comment, one entry per position
vocabulary/*.txt      every value, including unused ones
equipment.toml        mounts, cameras with a lens type or mount, lenses, adapters (format 2)
```

The format is a superset of the legacy layout, so migration and import share one parser. `rl import DIR` writes only into a database without rolls, stock or dictionary values, checks the manifest counts and keeps UUIDs. TOML comments are not restored; the originals stay in the migration archive.

`rl backup`, and automatically before a schema upgrade: `sqlite3.backup()` into `.roll/backups/roll-<time>-v<N>.db`. Copies are not deleted automatically. Restore by closing the applications and copying the file back.

Export and backup restore metadata only. Restoring scans and contact sheets needs a copy of the archive files.

## CLI compatibility

| Command | Behavior |
|---|---|
| `init`, `config`, `update`, `--version`, `sheet`, `web`, `search`, `stats`, `vocab`, `tags add`, `features add`, `batch`, `stock add/list/edit/process/failed` | flags and meaning kept |
| `load` | kept; no folder is created, prints a hint about `rl scans` |
| `scan` | archive tree and photo count of linked folders |
| `status` | "unlinked folders" instead of "unindexed folders", plus "rolls without scans folder" |
| `search` | label: `name`, else folder name, else `date · film · camera` |
| `normalize` | plan from the database, moves as above |
| `normalize --photos` | unchanged |
| `normalize --tags` | kept for one minor release: does nothing, prints the existing "already normalized" message and a deprecation warning |
| `doctor` | drops checks of `roll.toml`, vocabulary files and `.roll/config.toml`; adds the checks above |
| new | `migrate [--dry-run]`, `export`, `import`, `backup`, `scans [PATH]` (interactive roll choice) |

The web import no longer reads `roll.toml` next to the scans. New archives get no `.roll/config.toml`; existing ones keep it untouched and ignored.

## Testing

Real SQLite in temporary archives. Mocks only for disk failures. Existing tests tied to `roll.toml` are rewritten against the database.

- Schema: a new database and an upgraded one produce the same DDL.
- Services: status transitions; `load_from_stock` atomicity; rename and merge keep links; Cyrillic keys.
- Init and migration: first `init`; `init` again; `init` after a failure that left `.roll/archive.lock` and `roll.db.tmp`; `migrate + migrate` in parallel; `init + migrate` on a legacy archive; legacy archive with only `stock.toml`; dry run; failed verification leaves no `roll.db`.
- Export → import: two stock positions of one film with different comments; UUIDs; unused dictionary values; `extra` with date, datetime, float, nested table and array; roll without folder; Cyrillic; refusal on a non-empty database; manifest mismatch.
- Folders: every `finish_move` state, including recovery after moving an empty folder; crash after transaction 1 and after the rename; refusal while a row is kept; normalize interrupted mid-plan; attach in all three states, repeated after a partial copy, with name conflicts and identical files; two concurrent attaches to one roll; `rl doctor --fix` while a copy holds the lock.
- Concurrency: two connections writing with `BEGIN IMMEDIATE`; metadata edits during a folder operation.
- Web: thin API tests with `TestClient`, including 409 on a held lock.

## Plan

1. Data layer: `db.py`, archive lock, schema, services for rolls, stock, dictionaries and scans.
2. Migration and portability: legacy parser, `migrate`, `init`, `export`, `import`, `backup`, state check.
3. CLI on services: `rl scans`, doctor, normalize, status, scan, `--tags` stub, removal of old modules.
4. Web on services with current features: UUIDs, paths from the database, sheet watcher from the database.
5. PR 2: stock, `loaded` rolls, status correction, field editing and dictionaries in the web interface.
6. Documentation, README, `AGENTS.md`.

PR 1 is accepted when a dry run on a copy of a real archive gives the expected report, the migration verifies and a second run writes nothing, every CLI command works without reading TOML, moving the archive folder breaks nothing, and `unittest` and `ruff` pass.

## Decisions

| Decision | Reason | Cost |
|---|---|---|
| Services over `Connection`, no ORM | project size | SQL lives in services |
| One exclusive lock for folder operations | simple, safe against duplicate work, released on process death | long copies delay other folder operations; local filesystems only |
| Database first, filesystem second, forward only | one code path for normal completion and recovery | ambiguous states need a person |
| Temporary data only in `.roll/tmp/` | doctor can prove what it deletes | rename requires the archive on one filesystem |
| `os.replace` under the lock to publish | no hard links needed (exFAT) | protects only against processes that take the lock |
| `extra` as TOML text | exact types | not queryable |

## Risks

- An open database under iCloud, Dropbox, SMB or NFS can be damaged, and `flock` is unreliable there. Docs say so; doctor warns when WAL is unavailable.
- Copying the archive while the applications run can catch `-wal` and `-shm` files mid-write. Close the applications or use `rl backup`.
- Manual folder changes bypass the lock. Doctor reports their effects.
