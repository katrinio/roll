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
ruff format --check .
mypy src
pytest
```

## Types

`mypy src` reads its settings from `pyproject.toml`, so a local run and CI give the same result. The goal is `--strict` for `src` and `tests`, in the stages of [#107](https://github.com/katrinio/roll/issues/107). Settings only get stricter.

- **Fix the cause**, not the message. No file or module is left out of the check.
- **`type: ignore`** names its code and, on the same line, the reason.
- **`Any` and `cast`** only where data without types comes in, such as a row of `sqlite3` or a library, with the reason.
- **A new version of mypy** can find new errors, so it gets its own pull request.

## Tests

`pytest` runs everything in four processes. A test file stays in one of them. Each process has its own temporary `HOME`, see `tests/__init__.py`.

| Folder and marker | What it tests | Needs |
|---|---|---|
| `unit` | one module, called directly | Node for the JavaScript modules |
| `integration` | the HTTP API, the CLI, a process or a script | Node, `sqlite3` |
| `ui` | the pages in a browser | Google Chrome |
| `smoke` | the main commands of the real `rl` | |

`visual` is a registered marker without tests yet. Helpers for several folders are in `tests/support.py`.

```bash
pytest -m "not ui"                            # without the browser
pytest -n 0 tests/integration/test_web.py     # one file, in this process: for a debugger
pytest --cov --cov-report=term-missing        # with coverage
```

- **A missing tool.** Without Node, Chrome or `sqlite3` the tests that need them are skipped. In CI a skipped test is a failure.
- **Browser.** Playwright drives the installed Google Chrome; no other browser is downloaded. A failed test leaves a screenshot and a trace of each page in `test-results/`, which git ignores. Open a trace with `playwright show-trace FILE`. All data in them is made up.
- **Coverage** counts the lines and the branches of the Python code, also in the `rl` processes that the tests start. The exception is the `rl serve` of `test_server_log.py`, which gets a clean environment. It says nothing about the JavaScript in `static/`: the browser and Node tests run that code, but nobody measures it. Do not exclude code to get a better number. The long-term goal is 98%.
- **Coverage by component** groups the same numbers by the [domain components](architecture.md#domain-components). It reads a finished report and runs no tests:

  ```bash
  pytest --cov --cov-report=xml:test-results/coverage.xml
  python scripts/coverage_by_component.py test-results/coverage.xml
  ```

  - **Sums, not averages:** the covered and all lines and branches of the files are added up. Each file counts once, and the sums must equal the totals of the report.
  - **Whole files:** `server_catalog.py` counts for Scans & Sheets, although its `publish` belongs to Portability. Do not move code to get a better number.
  - **A new module** of Core needs a component in `OWNERS` of the script and in the table of [architecture.md](architecture.md#domain-components). A test fails without the first.
  - **No threshold of its own:** only the common `coverage-threshold` can fail a pull request.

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

## CI

`.github/workflows/tests.yml` runs on pull requests, and before a release on pushes to `main`:

- **🎨 Code style** — `ruff check .` and `ruff format --check .`
- **🔎 Type checks** — `mypy src`, see [Types](#types)
- **🧪 Tests** — `pytest` with coverage. It fails below `coverage-threshold`, the percent of lines and branches together. Raise it when the coverage grows, never lower it to pass.
- **🐳 Docker** — builds the production image and checks that it has no test tools. Pull requests only: a release builds the image during the deploy.
- **🧩 Coverage by component** — the table [above](#tests) in the summary of the run, from the artifact of the tests. Pull requests only, and not a required check.

The first three come from `python-quality.yml` of [shared-utils](https://github.com/katrinio/shared-utils). The summary of a run shows the passed, failed and skipped tests, the 10 slowest and the coverage. The artifact `test-results-3.15` keeps the JUnit and coverage XML, and the screenshots and traces of failed browser tests, for 14 days.
