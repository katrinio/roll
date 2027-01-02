# AGENTS.md

Shared instructions for AI coding agents. `roll` is a small Python CLI (`rl`) and local web viewer for a film photography archive. Humans start with [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/_index.md](docs/_index.md); this file does not repeat them.

## Engineering principles

- KISS, YAGNI, DRY. Prefer simple, explicit, readable code.
- No premature abstractions, speculative features or configuration nobody asked for.
- Prefer the standard library and existing dependencies. Ask before adding a dependency.
- Follow the existing architecture and style. Match the surrounding code.
- Delete dead code instead of keeping it. Do not add compatibility layers unless existing archives need them.
- Comment only the non-obvious why. No docstrings that restate the code.

## Project layout

- `src/roll/app/workspace/` is Core: data, rules, contact sheets. It imports no Typer, Click, prompt-toolkit, FastAPI or Pydantic, and nothing from the web or the CLI. A rule about data lives here once.
- `src/roll/cli.py` only wires Typer commands. The logic of the CLI is in `app/flows/` (interactive flows), `app/archive/` (archive-wide commands), `app/diagnostics/` and `app/config.py`.
- The web and the CLI do not import each other; only `rl web` and `rl serve` start the web. `tests/unit/test_borders.py` checks these borders.
- Design a feature for the server web. A CLI version is not required: add a command only for import, export, backup, diagnostics or automation.
- User-facing CLI strings live in `src/roll/messages/`, not inline.
- `src/roll/web/` is the web, on the server and local: FastAPI plus vanilla JS in `static/`. No frontend build step, no external assets.
- Tests are in `tests/`, in a folder by level: `unit`, `integration`, `ui`, `smoke`. `pytest` runs them; see [docs/development.md](docs/development.md#tests).
- Architecture, file formats and exact rules: [docs/architecture.md](docs/architecture.md), [docs/reference.md](docs/reference.md).

## Design first

For changes to architecture, data models or storage, migrations or integrations, use the `roll-architect` skill (`.agents/skills/roll-architect/`, shared with Claude Code through `.claude/skills/`). Agree on the design with the user before implementing. Skip it for small changes.

## Quality gates

Python 3.15 or newer. Set up with `pip install -e '.[dev]'` (see [docs/development.md](docs/development.md)).

| Check | Command | Where |
|---|---|---|
| Lint | `ruff check .` | CI, pre-commit |
| Format | `ruff format .` | CI, pre-commit |
| Types | `mypy src` | CI |
| Tests | `pytest` | CI, with the minimum coverage |
| Hooks | `pre-commit run --all-files` | local |

- During development run the relevant test module, for example `pytest -n 0 tests/integration/test_web.py`.
- Before finishing run lint, format check, `mypy src` and the full test suite. CI runs all four on every PR.
- Report only checks you actually ran. If one cannot run, say so and why.
- Do not install tools or change CI without asking.
- The Ponytail plugin is a Claude Code plugin (`ponytail@ponytail`), not a shell command. If it is available, run its review (`/ponytail-review`) on the final diff to find simplifications and extra code. If it is not available, do that review by hand.

## Minimal diff

- Do only the requested task. No drive-by refactoring.
- Do not reformat or touch unrelated files. If the pre-commit hook reformats one, check why before including it.
- Do not rewrite working code without a stated reason.
- Review the full `git diff` before finishing and remove unneeded changes.
- Prefer removing complexity to adding code.

## Testing

- Test public behavior, not implementation details.
- Skip trivial, redundant or duplicate tests.
- Use `subTest` when it makes cases easier to read.
- Write new tests and shared fixtures in the style of pytest. Do not rewrite a working `unittest.TestCase` only for the syntax.
- Put a test into the folder of its level; the folder gives it the marker.
- Add a regression test for every fixed defect. Confirm it fails without the fix.
- Use real temporary directories and files. Mock only system boundaries such as a folder picker or a failing disk.
- Never edit a test only to turn CI green. Fix the code or explain why the expectation was wrong.

### Isolation

Any run of Roll that is not the user's own use of it, a test, an experiment, a benchmark or a check by hand, must not reach real user data: `~/.config/roll`, a real archive, its backups.

- Set all three for every run: a temporary `HOME`, a temporary `XDG_CONFIG_HOME` inside it, and an archive built in a temporary folder. `rl` started without them reads and writes the config of the user.
- A script sets them in its first lines, with `set -eu`, before it writes any file. Never write to `$HOME/...` in a script that has not set `HOME` itself. Check it after every edit of the script.
- Parallel runs get a home and an archive each.
- To check with a real archive, copy it first and work only with the copy. Compare checksums of the original before and after.
- The package `tests` sets a temporary home before Roll is loaded. Every test module imports it, and the run stops if Roll came first. Do not work around it.

```sh
set -eu
tmp="$(mktemp -d)"
export HOME="$tmp/home" XDG_CONFIG_HOME="$tmp/home/.config"
mkdir -p "$XDG_CONFIG_HOME" "$tmp/archive"
```

## Data integrity

- The archive is the user's data. Never delete or overwrite original photos without explicit permission.
- Destructive or bulk operations build a plan first and ask for confirmation.
- Write files atomically (temporary file, then replace). Keep file permissions.
- Metadata lives only in `.roll/roll.db`; never read or write `roll.toml` outside `app/workspace/legacy.py` (migration and export). Keep unknown fields in `extra` with their TOML types.
- Changing the on-disk format needs a migration path for existing archives and an update to the docs.
- Migrations call live code (`db.upgrade`): before changing a function that one calls, put its old form next to the migration. An old database must get the same result in every release.

## Analytics

`rl serve` reports usage of people who agreed: [docs/analytics.md](docs/analytics.md).

- A new user-facing action in server mode: decide with the user whether it needs an event. Not every feature does.
- Never send what a user typed or chose: only counts, fixed words and field names.
- A new event or property goes into `EVENTS`, the table in `docs/analytics.md` and `tests/integration/test_analytics.py`. Anything missing from `EVENTS` is dropped silently.
- Send it after the change is saved. A refused action sends nothing.
- Do not rename an event or change its meaning: old and new data stop being comparable. Add a new one.
- A new kind of data needs a new consent text, and people who already agreed must be asked again. Ask the user first.

## Documentation

- Update docs in the same change when CLI behavior, the database schema or the export format changes: [docs/architecture.md](docs/architecture.md), [docs/reference.md](docs/reference.md) and [docs/storage.md](docs/storage.md). Update the README when user-visible behavior changes.
- Before finalizing any PR, review `README.md` against the actual behavior in the final diff. Check feature descriptions, screenshots and examples affected by the change, setup commands, requirements, and links. Update only what is stale, in the same PR; never document planned functionality as shipped. If no change is needed, state that the README was reviewed and remains current in the final report.
- Link to existing docs instead of copying them.
- Keep the existing style: short, scannable, English.

### Screenshots

Before finalizing a PR that changes the interface, compare every screenshot of `README.md` and `docs/` with the real pages: the whole image, not only the part you changed. Retake the stale ones yourself in the same PR.

- **README** (`readme-roll-*`): the owner's catalog alone, kept in `~/roll-readme-archive` on the owner's computer. Work with a temporary copy of it on an isolated `rl serve` (see [Isolation](#isolation)) and compare checksums of the original before and after. If it is missing, tell the user.
- **Tests, experiments and other docs:** synthetic or demo data only, never the owner's catalog.
- Never take screenshots from the server backups: they hold catalogs of other users.
- Publish no new personal data: show only rolls, tags, notes and equipment that the current image shows already. Anything else, and any secret, stays out or needs the user's consent.
- Never go to production for data without a separate consent, also not to refresh that catalog.

## Issues

Six labels name the [domain components](docs/architecture.md#domain-components) that an issue changes: `component:film-stock`, `component:equipment`, `component:rolls`, `component:scans-sheets`, `component:portability`, `component:accounts`.

- Set a label when the rules or the data of the component change, not when they are only read or shown. One issue can have several.
- `component:portability` also goes to a change of the export format or of the migration from TOML.
- No component label: an issue only about the interface, CI, tests, deployment, docs or a mechanism such as `db.py` or `dictionaries.py`.
- When a component depends on an open product decision, leave its label out and add it after the decision.
- Component labels do not replace the type and the priority: keep those as they are.
- Create, rename or delete a component label only together with the map in `docs/architecture.md`, and after the user agrees.

## Git workflow

- Branch from the up-to-date `next`. Open PRs against `next`.
- Use small, logically complete commits with Conventional Commits messages (`feat:`, `fix:`, `docs:`, `chore:`, `refactor:`). Releases are generated from them.
- Never merge a PR yourself. Never force push.
- Do not touch uncommitted changes you did not make. Check `git status` first.
- Open a PR only when asked.

### How each pull request is merged

| From → to | Method | Why |
|---|---|---|
| feature → `next` | squash | one change, one commit, one line in the release notes |
| `next` → `main` | merge commit | a release: the commits stay the same in both branches |
| `main` → `next` | merge commit, only when the fast-forward after a release is not possible | joins the histories again without a force push |

A ruleset lets `main` change only through a pull request with a merge commit. Another one requires the four checks of `tests.yml` there: Code style, Type checks, Tests and Docker. It knows them by name, so after renaming a job change the ruleset too, or the release pull request waits forever. A skipped check counts as passed: never turn one off to merge. For `next` GitHub allows every method, so check it before merging. A squash or rebase between `next` and `main` copies the commits: the branches diverge, and the next release counts the same `feat:` or `fix:` again.

### Releases

A push to `main` with a `feat:` or `fix:` commit releases and deploys to production ([docs/deployment.md](docs/deployment.md)). Release only when the user asks.

1. Open a pull request from `next` to `main` and wait for green CI.
2. When the user allows it, merge with a merge commit: `gh pr merge <number> --merge`.
3. Check the release and the deployment.
4. Fast-forward `next` to `main`:

```sh
git fetch origin &&
  git merge-base --is-ancestor origin/next origin/main &&
  git push origin origin/main:refs/heads/next
```

If step 4 stops, `next` has commits that `main` does not: never force. Ask the user, and if they agree, open a pull request from `main` to `next`. GitHub deletes merged branches by itself, but a ruleset keeps `next` and refuses a force push to it.

### Git and shell experiments

The checkout of the user is not a place to try things. These rules are mandatory.

- Experiment only in a separate worktree or a temporary copy. Never run an experimental `commit`, `rebase`, `reset` or `checkout` in the checkout of the user.
- Before the first command that changes anything, check that the isolated place was created, that the current folder is that place, and that the branch is the expected one.
- Stop at once if any part of this setup fails. Nothing after it may run: `a && cd b; c` still runs `c` in the old folder.

```sh
set -euo pipefail
git -C "$repo" worktree add -q -b "$branch" "$tree" origin/next
cd "$tree"
test "$(git rev-parse --show-toplevel)" = "$(pwd -P)"
test "$(git branch --show-current)" = "$branch"
```

## Definition of Done

1. The change matches the task, nothing more.
2. You reviewed the full diff and removed extra code and unrelated edits.
3. Lint, format, types and tests passed, and you ran them.
4. Docs are current; the README has been explicitly reviewed and updated if necessary. Stale [screenshots](#screenshots) are retaken in the same PR, not left to the user.
5. The final report states what changed, which checks ran, and what remains unverified or limited.
