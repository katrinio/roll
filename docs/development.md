# Development

A working guide for local development. Architecture and command effects — see [docs/architecture.md](architecture.md), terms and exact rules — see [docs/reference.md](reference.md), quick start — see [docs/getting-started.md](getting-started.md).

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

If `.venv` already exists, this is usually enough:

```bash
pip install -e '.[dev]'
```

## Pre-commit

```bash
pre-commit install
pre-commit run --all-files
```

`pre-commit` uses the same `ruff` as CI.

## Checks

```bash
ruff check .
PYTHONPATH=src python -m unittest discover -s tests
```

`tests/test_browser.py` drives the installed Google Chrome with Playwright; no other browser is downloaded. Without Chrome these tests are skipped locally and fail in CI.

The path of a user through the pages is in [smoke-test.md](smoke-test.md); `tests/smoke_server.py` starts an isolated server for it.

## CLI Map

| Flow | Command | Reads | Writes | Auto-fix |
|---|---|---|---|---|
| Setup | `rl init /path/to/archive`, `rl migrate [--dry-run]` | filesystem, old TOML files | global config, database | no |
| Config | `rl config`, `rl config lang`, `rl config lang EN`, `rl config lang RU` | global config | global config | yes, via `rl doctor --fix` |
| Stock | `rl stock add`, `rl stock list` | database | stock | no |
| Roll creation | `rl load`, `rl load --manual` | database | roll, stock | no |
| Roll status | `rl stock process`, `rl stock archive`, `rl stock failed`, `rl stock restore`, `rl batch process` | database | roll, stock | no |
| Metadata | `rl features add`, `rl tags add`, `rl batch` | database | roll, dictionaries | no |
| Scans | `rl scans [PATH]` | database, selected folder | roll folder, copied scans, derived JPEG | no |
| Browser | `rl web` | database, selected folder | stock, roll, copied scans, derived JPEG | on confirmation |
| Contact sheets | `rl sheet [ROLL] [--force] [--watch]` | config, database, scans | derived JPEG | yes |
| Read-only | `rl search`, `rl scan`, `rl status`, `rl stats`, `rl vocab` | database, archive folders | no | no |
| Integrity | `rl doctor`, `rl doctor --fix` | global config, database, archive folders | no | yes |
| Normalization | `rl normalize`, `rl normalize --photos` | database, archive folders | roll folders | yes |
| Copies | `rl backup`, `rl export [DIR]`, `rl import DIR` | database, export folder | backup file, export folder, empty database | no |

`rl load --manual` creates a roll from the film dictionary without changing stock.
For `rl features add` and `rl tags add` you can enter several values separated by commas. Autocomplete works per value, duplicates aren't written, `_` is allowed inside a value.
`rl config lang` applies immediately in the current process because user-facing messages resolve the language at render time. The interface chooses it with `set_language`: the CLI from its config when `app/config.py` is imported, `rl web` and `rl serve` always English. It is global: one process, one interface, one language.
`rl doctor` checks the global config, the archive database, roll folders and unfinished folder moves. Its diagnostics stay in English; only the user-facing UI is localized.
Package version comes from git tags at build time. In a source checkout, `rl --version` falls back to the latest git tag if package metadata is not installed.
`rl update` prints package manager update guidance. It does not reinstall the package.

## Dependency Slimming

The main Homebrew install-time cost is Python packaging work, not archive download size.

Current runtime split:

- `prompt-toolkit` powers the fuzzy prompts used by `rl stock add`, `rl load`, and edit flows;
- `typer` provides command parsing, help output, prompts, and confirmation dialogs;
- `typer` also pulls in `click`, `rich`, `shellingham`, `markdown-it-py`, `mdurl`, and `pygments`.

That means the cleanest path to a lighter install is:

1. keep `prompt-toolkit` for interactive selection and autocomplete;
2. replace `typer` with a stdlib parser plus small local prompt/confirm helpers;
3. keep output styling minimal so `click` is no longer needed just for color.

This preserves the important UX bits:

- subcommands and flags stay the same;
- fuzzy selection stays available in interactive flows;
- confirmations and prompts stay in place;
- Homebrew no longer needs to vendor the whole `typer` runtime stack.

## CI

GitHub Actions runs:
- `ruff check .`
- `python -m unittest discover -s tests`

The workflow triggers on pull requests and pushes to `main`.
