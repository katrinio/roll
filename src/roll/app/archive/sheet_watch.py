"""Poll the same snapshots for startup reconciliation and continuous watching."""

import sqlite3
import time
from pathlib import Path

from roll.app.workspace.sheets import (
    Settings,
    Snapshot,
    SnapshotChanged,
    inspect,
    needs_update,
    rebuild,
)
from roll.app.archive.search import find_rolls
from roll.app.workspace.archive_db import state as archive_state
from roll.app.workspace.rolls import Roll
from roll.app.workspace.statuses import WITH_SHEET


def sync_sheets(
    archives: list[Path],
    *,
    warn,
    selected: Path | None = None,
    force=False,
    watch=False,
    startup=False,
    statuses=WITH_SHEET,
    settings=Settings(),
    debounce=1.0,
    interval=0.5,
):
    pending: dict[Path, tuple[Snapshot | None, float]] = {}
    checked: dict[Path, Snapshot] = {}
    errors: dict[Path, tuple[Snapshot | None, str]] = {}
    final_pass = False
    while True:
        folders: set[Path] = set()
        linked: dict[Path, Roll] = {}
        for archive in archives:
            if archive_state(archive) != "ready":
                continue  # sheets of a TOML archive wait for rl migrate
            try:
                # Read once per pass; no transaction stays open while sleeping.
                linked.update(
                    (archive / roll.scans_dir, roll)
                    for roll in find_rolls(archive)
                    if roll.scans_dir and roll.status in statuses
                )
            except (OSError, ValueError, sqlite3.Error) as error:
                warn(archive, error)
        folders.update(
            p
            for p in linked
            if (selected is None or p == selected)
            and not p.name.startswith(".")
            and not p.is_symlink()
            and not p.parent.is_symlink()
            and p.is_dir()
        )
        for folder in (pending.keys() | checked.keys()) - folders:
            pending.pop(folder, None)
            checked.pop(folder, None)
        for folder in sorted(folders.intersection(pending) if final_pass else folders):
            state = None
            try:
                state = inspect(folder, settings, linked.get)
                if (
                    folder in errors
                    and errors[folder][0] is not None
                    and errors[folder][0] != state
                ):
                    errors.pop(folder)
                if state is None or state == checked.get(folder):
                    pending.pop(folder, None)
                    if state is None:
                        checked.pop(folder, None)
                    continue
                previous, since = pending.get(folder, (None, 0))
                if state != previous:
                    if not needs_update(folder, state, force and folder not in checked):
                        checked[folder] = state
                        pending.pop(folder, None)
                        continue
                    pending[folder] = state, time.monotonic()
                    continue
                if time.monotonic() - since < debounce:
                    continue
                pending.pop(folder)
                updated = rebuild(folder, state, settings, warn)
                checked[folder] = updated or state
                if updated is not None:
                    yield folder
            except SnapshotChanged:
                pending[folder] = None, 0
            except (OSError, ValueError) as error:
                pending.pop(folder, None)
                failure = state, str(error)
                if errors.get(folder) != failure:
                    warn(folder, error)
                    errors[folder] = failure
        if final_pass or (not watch and not pending):
            return
        # Startup gives all rolls one shared stability window.
        final_pass = startup
        time.sleep(debounce if startup else interval)
