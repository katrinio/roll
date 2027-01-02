# Web-first architecture design

Issue [#35](https://github.com/katrinio/roll/issues/35). Status: approved on 31 December 2026; the goal of D6 was extended on 2 January 2027. Steps 1–3, 5 and 6 are implemented; step 4 continues in [#107](https://github.com/katrinio/roll/issues/107). Audited version: 0.24.0.

The server web is the product. Core holds the rules, the CLI is a helper. This document records the audit, the decisions, the steps and what they depend on.

## Decisions

| # | Decision | Reason | Rejected |
|---|---|---|---|
| D1 | The **server web** (`rl serve`) leads. The local web (`rl web`) is supported, but a new feature need not work there | Users work on the server | Equal features in both |
| D2 | The **interactive CLI is in maintenance mode**: it works and gets fixes, no new features. No command is removed | Parity slowed down product changes | Removing commands |
| D3 | **Four files move** and a test guards the borders | The borders mostly exist already | Renaming everything to `core/`, `web/`, `cli/`: about 65 files, no gain in behavior |
| D4 | The **web is always English**. The CLI keeps its Russian and English texts | Today one page can mix both languages | Dropping Russian |
| D5 | **No Alembic.** Roll keeps its own migrations, copies `auth.db` before an upgrade and tests the restore | [Comparison](#migrations-and-alembic) | Alembic with SQLAlchemy |
| D6 | **mypy in stages,** up to `--strict` for `src` and `tests` | [Types](#types-mypy) | `--strict` for everything at once |
| D7 | **Pydantic stays at the API border.** Unknown fields are refused; this does not turn on strict types | [Input](#input-pydantic) | Pydantic in Core, config or import; strict mode everywhere |
| D8 | **Python 3.15 is not part of this work,** not even in CI | It will be one task for all projects of The Hub | A second Python version in the CI of Roll |
| D9 | **Two small log fixes come first,** in Roll and in Nginx, without Hub Kit. Hub Kit follows in #37, after step 3 | Sensitive URL values must not wait for a refactoring or a new dependency | One large logging change before or after #35 |
| D10 | **After step 3 and #37 priorities are reviewed.** The rest of #35 does not block the product | Steps 1–3 bring most of the value | Finishing #35 first |

## Order and dependencies

1. **Roll log fix: done** in 0.24.1, [#38](https://github.com/katrinio/roll/pull/38). The access log of uvicorn is off, and a test guards it.
2. **Nginx log fix: done** on 31 December 2026, [the-hub-infra#14](https://github.com/katrinio/the-hub-infra/issues/14).
3. **#35, steps 1–3.** They are merged into `next` after review. Released in 0.25.0.
4. **[#37](https://github.com/katrinio/roll/issues/37):** structured logs with Hub Kit v1.4.0. Implemented.
5. **Review of priorities:** steps 4–6 of #35 and the product issues #29–#34.

| Work | Depends on | Notes |
|---|---|---|
| **Roll log fix** | nothing | Done in 0.24.1: `access_log=False`, no Hub Kit |
| **Nginx log fix** | nothing | Done. Independent of the Roll fix: each of the two writes its own log |
| **Step 1** | nothing | Moves files, so no other branch should be open on them |
| **Step 2** | 1 | Shared rules go to their final place |
| **Step 3** | 1 | Independent of step 2 |
| **#37** | steps 1–3 | Takes over F6 below |
| **Steps 4, 5, 6** | 1; the review | Independent of each other. 4 is easier after 2 |
| **Python 3.15** | a shared task of The Hub | [What is known](#python-315) |

## Logs

Some addresses of Roll carry short-lived values, such as the code of an invitation. They must not be stored in logs.

- **From 0.24.1 until #37** Roll writes no line per request. Startup, warnings and errors stay.
- **#37** brought requests back without real addresses: Hub Kit writes the route template, such as `/invite/{code}`, and a request ID. Only `rl serve` uses it. The CLI and `rl web` write for people and work without the `server` extra.
- **The upgrade notice** (F6) moved in #37: Core reports it through `logging`, the CLI still shows the versions and the path of the copy.
- **Open residual risk:** the `error_log` of Nginx. Its format cannot be changed, and it can hold the address of a request that failed. It is limited to rare critical failures for now. It goes away if Roll stops carrying codes in addresses: [#43](https://github.com/katrinio/roll/issues/43).
- **Old logs are not deleted.** How long to keep them is decided separately, after looking at what they hold and how long it stays valid.

## Audit

### Layers before step 1

| Path | What it is |
|---|---|
| `app/workspace/` | Core: rolls, stock, films, equipment, statuses, scans, database, accounts. One exception: `config.py`, the config of the CLI |
| `app/archive/` | A mix. Core: `sheets.py`, `server_catalog.py`. Web: `web_rolls.py`. CLI: the rest |
| `app/flows/`, `app/diagnostics/`, `helpers/`, `cli.py` | CLI |
| `web/` | Web |
| `messages/`, `filesystem.py`, `version.py` | Shared base. Imports none of the others |

`rl web` and `rl serve` share the database, the rules, most routes and all pages. They differ in users, scans and how a sheet is made: Pillow next to the scans, or the browser and `.roll/sheets/`. That difference is real and stays.

### Findings

| # | Finding | Handled in |
|---|---|---|
| F1 | The web reaches no Typer, Click or prompt-toolkit, not even indirectly. Nothing checks this | 1 |
| F2 | `workspace/scans.py` imports `archive/sheets.py`, which imports `workspace`: a cycle between Core and the mixed folder | 1 |
| F3 | "A complete sheet of added scans archives the roll" is decided twice: `web_rolls.add_sheet` and `storage_commands.scans` | 2 |
| F4 | How a camera form is applied is decided inside the route `POST /api/cameras` | 2 |
| F5 | Texts of Core take their language from `~/.config/roll/config.toml`. With `lang = "RU"`, `rl web` answers in Russian and in English | 2 |
| F6 | `db.connect` prints the upgrade notice to stderr | #37 |
| F7 | `auth.db` is upgraded without the copy that archives get. Only the snapshot of `deploy.sh` covers it | 3 |
| F8 | Migrations 4 and 5 call live code: `normalize_lenses`, `from_processed`. Tests with filled databases of versions 1–4 would show a change | 3 |
| F9 | Most API models ignore unknown fields: a misspelled one is lost with a 200 answer | 5 |
| F10 | `archives = "/x/y"` in the config is read as the list `/`, `x`, `/`, `y` | 5 |
| F11 | `edit()` in `flows/stock.py` and `flows/stock_edit.py` is reachable from no command | 1 |
| F12 | `create_app` holds both web modes, with two short versions of `/api/import` and `/api/rolls/{id}/sheet` | Left as it is |

## Target architecture

```
      Web  (web/)              CLI  (cli.py, app/flows, app/archive,
          │                         app/diagnostics, app/config.py, helpers)
          └────────────┬────────────────┘
                       ▼
              Core  (app/workspace/)
                       ▼
     Shared base  (messages, filesystem.py, version.py)
```

1. Core imports no Typer, Click, prompt-toolkit, FastAPI or Pydantic, and nothing from Web or CLI.
2. Web and CLI do not import each other. The exceptions are `rl web` and `rl serve`, which start the web.
3. A rule about data lives in Core once. Web and CLI translate input, output and errors.
4. The interface chooses the language. Core and the shared base do not read the user's config. The language is global for the process: one process runs one interface in one language. Two languages at once, such as one per web user, would need it passed with each request.
5. A feature is designed for the server web. It gets a command only for import, export, backup, diagnostics or automation.

No repositories, service classes, ORM or event bus: nothing in the audit needs them.

## CLI commands

| Status | Commands | Purpose |
|---|---|---|
| **Supported** | `init`, `migrate`, `config`, `config lang`, `update`, `web`, `serve` | Setup and starting the web |
| **Supported** | `backup`, `export`, `import`, `publish` | Safety and moving of data |
| **Supported** | `doctor`, `normalize`, `sheet`, `scans` | Local folders, which the server never sees |
| **Supported** | `search`, `batch`, `batch process`, `status` | Automation and bulk changes |
| **Maintenance** | `load`, `stock add/load/list/process/archive/failed/restore`, `tags add`, `features add`, `vocab`, `stats`, `scan` | Daily work that the web does |

Maintenance means: the command keeps working with the current data and rules, defects are fixed, new fields and features are not added. When a product change makes such a command wrong, it is corrected or refuses with a clear message. Removing a command needs its own approval.

## Migrations and Alembic

Migrations are numbered SQL files plus `PRAGMA user_version`. Each runs in its own `BEGIN IMMEDIATE` transaction, after a copy of the database. There is no SQLAlchemy in the project.

The statements of the real migration 4 → 5, run through Alembic 1.20.1 with SQLAlchemy 2.1.10:

| Case | Roll | Alembic, basic setup | Alembic, own `BEGIN IMMEDIATE` handlers |
|---|---|---|---|
| Stopped in the middle, started again | continues | fails: `duplicate column name` | continues |
| Two starts at once | one upgrades, one waits | one fails: `alembic_version already exists` | both succeed |
| New packages | 0 | 5, 12 MB | 5, 12 MB |

- **Many databases.** Alembic upgrades one connection. The loop over users, the copies and the errors stay ours.
- **Files.** Migration 5 looks for contact sheets. That is Python code in both.
- **Links.** Batch mode copies a table and drops the old one. With foreign keys on, `ON DELETE CASCADE` can then delete tags and lenses. Migration 5 avoids this on purpose.
- **Downgrade.** It would have to be written and tested for each version and cannot restore merged data. The way back is a copy or a snapshot.
- **Older versions of Roll** refuse a newer database by `user_version`, so it would have to stay next to `alembic_version`.

**Reconsider when** Roll moves to a server database, gets SQLAlchemy for another reason, or several people write migrations in parallel.

**Added in step 3**

- Before an upgrade, `auth.db` is copied to `<data>/backups/auth-<time>-v<old>.db`, by the same function that copies archives. If the copy fails, the upgrade does not start.
- A test restores that copy: the users, invitations and answers about analytics are the same as before, and the next start upgrades it again.
- The steps to restore it by hand go to `docs/deployment.md`. The full way back stays `scripts/restore.sh`.
- A rule in AGENTS.md: before changing code that a migration calls, put its old form next to the migration.

## Types: mypy

The adoption is tracked in [#107](https://github.com/katrinio/roll/issues/107): current numbers, the pull requests and what CI requires after each. The audit of 0.24.0 found, with mypy 2.5.0:

| Level | Findings |
|---|---|
| Default | 64 |
| `check_untyped_defs` | 72 |
| `--strict` | 584, of which 457 are missing annotations or calls of functions without them |

None of the 72 is a defect that a user can see; they are imprecise annotations. The value is in later changes and in the contracts between layers. mypy does not check SQL: rows of `sqlite3` are `Any`.

1. The whole package passes with `check_untyped_defs`, `warn_unused_ignores` and `warn_redundant_casts`; CI runs it.
2. Core annotates every function: `disallow_untyped_defs` for `roll.app.workspace.*`, about 77 more findings.
3. What the server sends about a roll becomes a `TypedDict`.
4. The whole package passes with `--strict`; CI runs it.
5. The tests pass with `--strict` too; CI runs it. They need not reach it together with the package.

`--strict` for `src` and `tests` is the goal of all active Python projects: [shared-utils#7](https://github.com/katrinio/shared-utils/issues/7) decides the mypy version, the rules for exceptions and the shared workflow.

Every `type: ignore` names its code and reason. CI does not get green by less strict settings or by `Any` and `type: ignore` in bulk. Stages 2–5 can wait.

## Input: Pydantic

Two separate questions, decided separately:

| | Decision |
|---|---|
| **Unknown fields** | Refused with 422 in every request model |
| **Conversion of values** | Stays as it is. Forms rely on it: a checked box sends `"on"`, an ISO comes as text. A single field may become strict later, with its own reason and test |

- **Core** keeps frozen dataclasses and its own checks: the same rules must hold for the CLI, import and the web.
- **Config** has two fields. It gets one check: `archives` is a list of texts (F10).
- **Import and export** keep their own checks in `legacy.py`: they name the file and the field and keep unknown fields with their TOML types.

No new package is needed. **Risk:** a page opened before the deploy, or a form that sends an extra field, is refused. So the fields of every form are compared with its model first, and browser tests cover the forms.

## Steps

Each step is one pull request that can be released and reverted alone. None changes the schema, the export format or the set of commands. What users can notice is listed [below](#compatibility-releases-and-way-back).

### 1. Borders

- Move `archive/sheets.py` and `archive/server_catalog.py` to `workspace/`, `archive/web_rolls.py` to `web/`, `workspace/config.py` to `app/config.py`.
- `server_catalog.py` calls `filesystem.contact_sheet` directly. Today it takes `sheet_path` from `web_rolls.py`, which would point from Core to Web.
- Add the test of rules 1 and 2. Remove the unreachable `edit()`.
- AGENTS.md: the new layout, rule 5, and "a CLI version is not required for a feature". Update the code layout in `docs/architecture.md`.

**Done when**

- [x] Existing tests pass with changed import paths only.
- [x] The border test fails on a deliberate violation in each direction.
- [x] `rl --help` and the help of every command are the same as before.

### 2. Rules

- One Core function decides that a complete, current sheet archives the roll (F3). Building stays different: the CLI waits until the files stop changing, the web builds at once.
- One Core function applies the camera form (F4).
- The interface sets the language: the CLI from the config, `rl web` and `rl serve` always English (F5). About 50 help texts are resolved while the CLI modules are imported, so the language must be set before that.

**Done when**

- [x] Each rule exists once, and both interfaces have a test that uses it. Only the web has a camera form.
- [x] With `lang = "RU"`, every error of `rl web` is English and the CLI, `rl --help` included, prints what it printed before. Two English texts were fixed: the hint without an archive and the answer of `rl init` had Russian lines.
- [x] Statuses and analytics events are the same as before.

### 3. Migrations

- The copy of `auth.db`, the restore test, the instructions and the rule [above](#migrations-and-alembic).

**Done when**

- [x] An upgrade that fails in the middle leaves a copy that opens with the same data.
- [x] The restore test passes, and the way back was rehearsed once on a copy of a server backup, with `scripts/restore.sh`: on 31 December 2026, 0.14.3 → step 3 → 0.14.3.
- [x] A start without a pending upgrade makes no copy.

### Review of priorities

After step 3 and #37 the owner compares steps 4–6 with the product issues. Decided on 2 January 2027: steps 5 and 6 finish #35, step 4 has its own issue, [#107](https://github.com/katrinio/roll/issues/107).

### 4. Types

- [x] The audit, the decision and the plan are agreed: [Types](#types-mypy).

Stages 1–5 are separate pull requests of [#107](https://github.com/katrinio/roll/issues/107). They do not hold #35 open.

### 5. Input

- [x] A misspelled field gets 422 on every route; values are converted as before.
- [x] Browser tests cover every form.
- [x] `archives` as a single text gives a clear error.

### 6. CLI docs

- [x] [docs/reference.md](reference.md#commands) shows the status of every command, as in the table above.

## Compatibility, releases and way back

- **Same as before:** archives, UUIDs, links, exports, commands. **Visible changes:** `rl web` is always English (step 2), unknown API fields are refused, and a config that cannot be read stops the command and is left as it is (step 5).
- **Way back:** deploy the previous tag. No step changes data, so no snapshot has to be restored.
- **Releases:** `refactor`, `test`, `docs` and `ci` commits publish nothing. Step 1 therefore reaches production together with the next `fix` or `feat`, and is checked again before that release. A release from `main` is deployed at once.
- **Before each release:** the full tests, and a decision GO or HOLD by the state of production, the results of the checks and the risk of the change. There is no fixed pause between releases. For steps 1–3 also export, import, backup and restore on a copy of a real archive.

## Python 3.15

For the shared task of The Hub. Checked on 31 December 2026, nothing was changed:

- all 293 tests pass on 3.15.2, without deprecation warnings from Roll;
- the Docker image builds on `python:3.15-slim` (ARM) and `rl serve` answers `/health`;
- ready packages for x86-64 exist for all dependencies except `hub-kit`, which is installed from source as today.

3.12 gets security fixes until October 2028, so there is no hurry.

## Not included

Found on the way, worth separate issues:

- Docker builds are not repeatable: the image takes the newest versions that fit the ranges, a rollback too.
- `poetry.lock` is used by nothing.
- The Homebrew formula installs 0.8.1.
- Copies in `.roll/backups` are never cleaned up.
