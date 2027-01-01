"""Scan folders of rolls. Every function here runs under the archive lock."""

import filecmp
import itertools
import os
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from roll.app.workspace import rolls, sheets
from roll.app.workspace.db import now, transaction
from roll.app.workspace.lock import archive_lock
from roll.messages import Storage

TMP = Path(".roll") / "tmp"


@dataclass(frozen=True)
class Unresolved:
    roll_id: str
    src: str
    dst: str
    reason: str


def ensure_folder(conn: sqlite3.Connection, archive: Path, roll_id: str) -> Path:
    """Return the roll folder, creating and linking one if needed."""
    archive = archive.resolve()
    with archive_lock(archive):
        roll = _ready(conn, archive, roll_id)
        if roll.scans_dir:
            folder = archive / roll.scans_dir
            _check_no_symlinks(archive, folder)
            folder.mkdir(parents=True, exist_ok=True)
            return folder
        folder = reserve(archive, roll.loaded_at)
        try:
            _link(conn, archive, roll_id, folder)
        except BaseException:
            folder.rmdir()
            raise
        return folder


def attach(conn: sqlite3.Connection, archive: Path, roll_id: str, source: Path) -> Path:
    """Add the scans directly inside source to a roll. Returns the roll folder."""
    archive = archive.resolve()
    source, files = source_scans(archive, source)

    with archive_lock(archive):
        roll = _ready(conn, archive, roll_id)
        folder = archive / roll.scans_dir if roll.scans_dir else None
        _check_no_symlinks(archive, folder or archive / roll.loaded_at[:4])
        if not (folder and folder.is_dir() and sheets.sources(folder, recursive=False)):
            _reject_duplicates(conn, archive, roll_id, files)
        if folder and folder.is_dir():
            _add_files(archive, folder, files)
            return folder
        if source.is_relative_to(archive):
            _check_linkable(conn, archive, source, files)
            _link(conn, archive, roll_id, source)
            return source

        def destination():
            if folder is None:
                return reserve(archive, roll.loaded_at)
            # the registered folder is missing: restore it at the same path
            folder.parent.mkdir(parents=True, exist_ok=True)
            folder.mkdir()
            return folder

        return _copy_in(conn, archive, source, files, destination, lambda: roll_id)[1]


def import_new(conn: sqlite3.Connection, archive: Path, source: Path, **values) -> str:
    """Create a roll from a scan folder. The roll appears only together with its folder link.

    values go to rolls.create. Returns the new roll id."""
    archive = archive.resolve()
    source, files = source_scans(archive, source)
    with archive_lock(archive):
        _reject_duplicates(conn, archive, "", files)
        if source.is_relative_to(archive):
            _check_linkable(conn, archive, source, files)
            scans_dir = _relative(archive, source)
            return rolls.create(conn, scans_dir=scans_dir, **values).id

        # rolls.create checks the date strictly; a bad one undoes the reserved folder.
        roll_id, _ = _copy_in(
            conn,
            archive,
            source,
            files,
            lambda: reserve(archive, values["loaded_at"]),
            lambda: rolls.create(conn, **values).id,
        )
        return roll_id


def check_new(conn: sqlite3.Connection, archive: Path, source: Path):
    """What attach would refuse for a new roll, checked without changing anything.

    Returns the resolved source and its scans."""
    archive = archive.resolve()
    source, files = source_scans(archive, source)
    if source.is_relative_to(archive):
        _check_linkable(conn, archive, source, files)
    _reject_duplicates(conn, archive, "", files)
    return source, files


def misplaced(conn: sqlite3.Connection, archive: Path) -> list[rolls.Roll]:
    """Rolls whose existing folder is not named after loaded_at."""
    return [
        roll
        for roll in rolls.list_all(conn)
        if roll.scans_dir
        and not _named_after(roll)
        and (archive / roll.scans_dir).is_dir()
    ]


def normalize(
    conn: sqlite3.Connection, archive: Path, roll_ids
) -> list[tuple[str, str]]:
    """Move each roll folder to YYYY/MM-DD, or the next free MM-DD-N. Returns the moves."""
    archive = archive.resolve()
    moved = []
    with archive_lock(archive):
        for roll_id in roll_ids:
            roll = _ready(conn, archive, roll_id)
            src = archive / roll.scans_dir if roll.scans_dir else None
            if src is None or _named_after(roll) or not src.is_dir():
                continue  # changed since the plan was shown
            _check_no_symlinks(archive, src)
            dst = reserve(archive, roll.loaded_at)
            try:
                begin_move(conn, archive, roll_id, src, dst)
            except BaseException:
                dst.rmdir()
                raise
            if not finish_move(conn, archive, roll_id):
                raise ValueError(str(Storage.MOVE_PENDING))
            moved.append((roll.scans_dir, _relative(archive, dst)))
    return moved


def reserve(archive: Path, loaded_at: str) -> Path:
    """Claim YYYY/MM-DD, or the next free MM-DD-N, with an atomic mkdir."""
    when = date.fromisoformat(loaded_at)
    year = archive / f"{when.year:04d}"
    _check_no_symlinks(archive, year)
    year.mkdir(exist_ok=True)
    base = when.strftime("%m-%d")
    for number in itertools.count(1):
        folder = year / (base if number == 1 else f"{base}-{number}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue


def begin_move(conn, archive: Path, roll_id: str, src: Path, dst: Path) -> None:
    """Record a move of src onto the reserved, empty dst. The database goes first."""
    with transaction(conn):
        conn.execute(
            "UPDATE rolls SET scans_dir = ?, updated_at = ? WHERE id = ?",
            (_relative(archive, dst), now(), roll_id),
        )
        conn.execute(
            "INSERT INTO fs_moves (roll_id, src, dst, src_empty, started_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                roll_id,
                _relative(archive, src),
                _relative(archive, dst),
                int(not any(src.iterdir())),
                now(),
            ),
        )


def finish_move(conn, archive: Path, roll_id: str) -> bool:
    """Complete an unfinished move from the filesystem state. False if it needs a person."""
    row = conn.execute(
        "SELECT src, dst, src_empty FROM fs_moves WHERE roll_id = ?", (roll_id,)
    ).fetchone()
    if row is None:
        return True
    src, dst, src_empty = archive / row[0], archive / row[1], row[2]
    if not dst.exists():
        state = "missing"
    elif dst.is_dir() and not any(dst.iterdir()):
        state = "empty"
    else:
        state = "full"
    if src.exists() and state != "full":
        _check_no_symlinks(archive, dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)  # POSIX replaces the empty reserved folder
    elif src.exists() or state == "missing" or (state == "empty" and not src_empty):
        return False
    with transaction(conn):
        conn.execute("DELETE FROM fs_moves WHERE roll_id = ?", (roll_id,))
    return True


def recover(
    conn: sqlite3.Connection, archive: Path, timeout: float = 30
) -> list[Unresolved]:
    """Finish interrupted moves and delete unused temporary data. Returns unresolved moves."""
    archive = archive.resolve()
    with archive_lock(archive, timeout):
        unresolved = []
        rows = conn.execute("SELECT roll_id, src, dst FROM fs_moves").fetchall()
        for roll_id, src, dst in rows:
            try:
                if finish_move(conn, archive, roll_id):
                    continue
                reason = str(Storage.MOVE_AMBIGUOUS)
            except (
                OSError,
                ValueError,
            ) as exc:  # one broken move must not stop the rest
                reason = str(exc)
            unresolved.append(Unresolved(roll_id, src, dst, reason))
        # Left by an init or migrate that died; safe to delete under the lock.
        for name in ("roll.db.tmp", "roll.db.tmp-journal"):
            (archive / ".roll" / name).unlink(missing_ok=True)
        used = {move.src for move in unresolved}
        tmp = archive / TMP
        for entry in tmp.iterdir() if tmp.is_dir() else ():
            if _relative(archive, entry) in used:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        return unresolved


def _named_after(roll):
    year, _, name = roll.scans_dir.partition("/")
    base = roll.loaded_at[5:]
    return year == roll.loaded_at[:4] and re.fullmatch(
        rf"{base}(-[2-9]|-[1-9]\d+)?", name
    )


def _copy_in(conn, archive, source, files, destination, record):
    """Copy scans into .roll/tmp, then record the roll and the move in one transaction.

    record() returns the roll id inside that transaction. After the commit the move only
    goes forward: finish_move here, or recover in rl doctor --fix if the process dies."""
    stage = _stage(archive)
    dst = None
    try:
        for photo, _ in files:
            shutil.copy2(photo, stage / photo.name)
        if sheets.sources(source, recursive=False) != files:
            raise ValueError(str(Storage.SCANS_CHANGED))
        dst = destination()
        with transaction(conn):
            roll_id = record()
            begin_move(conn, archive, roll_id, stage, dst)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        if dst is not None and not any(dst.iterdir()):
            dst.rmdir()
        raise
    if not finish_move(conn, archive, roll_id):
        raise ValueError(str(Storage.MOVE_PENDING))
    return roll_id, dst


def source_scans(archive: Path, source: Path):
    """The folder scans can be taken from, resolved, and the scans directly in it."""
    source = Path(source).expanduser()
    if not source.is_absolute() or not source.is_dir():
        raise ValueError(str(Storage.SOURCE_INVALID))
    source = source.resolve()
    if archive.is_relative_to(source) or source.is_relative_to(archive / ".roll"):
        raise ValueError(str(Storage.SOURCE_ARCHIVE))
    files = sheets.sources(source, recursive=False)
    if not files:
        raise ValueError(str(Storage.SCANS_NONE))
    return source, files


def _ready(conn, archive, roll_id):
    rolls.get(conn, roll_id)
    if not finish_move(conn, archive, roll_id):
        raise ValueError(str(Storage.MOVE_PENDING))
    return rolls.get(conn, roll_id)


def _link(conn, archive, roll_id, folder):
    with transaction(conn):
        conn.execute(
            "UPDATE rolls SET scans_dir = ?, updated_at = ? WHERE id = ?",
            (_relative(archive, folder), now(), roll_id),
        )


def _add_files(archive, folder, files):
    """Copy new files into a folder that has scans. Never overwrites."""
    existing = {
        path.name.casefold(): path
        for path, _ in sheets.sources(folder, recursive=False)
    }
    todo, conflicts = [], []
    for photo, _ in files:
        same = existing.get(photo.name.casefold())
        if same is not None and filecmp.cmp(photo, same, shallow=False):
            continue
        if same is not None or (folder / photo.name).exists():
            conflicts.append(photo.name)
        else:
            todo.append(photo)
    if conflicts:
        raise ValueError(str(Storage.SCANS_CONFLICT).format(names=", ".join(conflicts)))
    stage = _stage(archive)
    try:
        for photo in todo:
            shutil.copy2(photo, stage / photo.name)
            target = folder / photo.name
            if target.exists():
                raise ValueError(str(Storage.SCANS_CONFLICT).format(names=photo.name))
            os.rename(stage / photo.name, target)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _reject_duplicates(conn, archive, roll_id, files):
    names = [(path.name, info[0]) for path, info in files]
    query = "SELECT scans_dir FROM rolls WHERE scans_dir IS NOT NULL AND id <> ?"
    for (relative,) in conn.execute(query, (roll_id,)).fetchall():
        other = archive / relative
        if not other.is_dir():
            continue
        candidates = sheets.sources(other, recursive=False)
        if [(path.name, info[0]) for path, info in candidates] == names and all(
            filecmp.cmp(a, b, shallow=False)
            for (a, _), (b, _) in zip(files, candidates)
        ):
            raise ValueError(str(Storage.SCANS_DUPLICATE).format(folder=relative))


def _check_linkable(conn, archive, source, files):
    parts = source.relative_to(archive).parts
    if (
        len(parts) != 2
        or not (parts[0].isdigit() and len(parts[0]) == 4)
        or parts[1].startswith(".")
        or sheets.sources(source) != files
    ):
        raise ValueError(str(Storage.SOURCE_LAYOUT))
    if conn.execute(
        "SELECT 1 FROM rolls WHERE scans_dir = ?", (_relative(archive, source),)
    ).fetchone():
        raise ValueError(str(Storage.SOURCE_LINKED))


def _check_no_symlinks(archive, path):
    # A symlinked folder can lead outside the archive or to another disk.
    for part in [path, *path.parents]:
        if part == archive:
            return
        if part.is_symlink():
            raise ValueError(
                str(Storage.FOLDER_SYMLINK).format(path=_relative(archive, part))
            )


def _stage(archive):
    stage = archive / TMP / str(uuid.uuid4())
    stage.mkdir(parents=True)
    return stage


def _relative(archive, path):
    return path.relative_to(archive).as_posix()
