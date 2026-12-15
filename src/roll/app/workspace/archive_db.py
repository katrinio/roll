"""Archive database lifecycle: create, migrate, import, export and back up."""

import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from roll.app.workspace import db, legacy
from roll.app.workspace.db import transaction
from roll.app.workspace.lock import archive_lock
from roll.filesystem import find_roll_folders
from roll.messages import Storage

TMP_NAME = "roll.db.tmp"


class LegacyArchive(Exception):
    pass


@dataclass
class Report:
    status: str  # migrated, dry_run, already, blocked
    counts: dict[str, int] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def state(archive: Path) -> str:
    """ready: has a database; legacy: TOML data only; missing: neither."""
    if db.db_path(archive).is_file():
        return "ready"
    return "legacy" if is_legacy(archive) else "missing"


def is_legacy(archive: Path) -> bool:
    # .roll/ alone proves nothing: taking the archive lock creates it.
    workspace = archive / ".roll"
    if any(
        (workspace / name).exists()
        for name in ("stock.toml", "vocabulary", "config.toml")
    ):
        return True
    return archive.is_dir() and any(
        (folder / "roll.toml").exists() for folder in find_roll_folders(archive)
    )


def create_archive(archive: Path) -> bool:
    """Create an empty database. False if the archive already has one."""
    with archive_lock(archive):
        if db.db_path(archive).is_file():
            return False
        if is_legacy(archive):
            raise LegacyArchive(str(Storage.LEGACY_ARCHIVE))
        return _publish(archive, lambda conn: None)


def migrate(archive: Path, dry_run: bool = False) -> Report:
    """Move a TOML archive into SQLite once. The TOML files are never changed."""
    if dry_run:
        # No lock and nothing in .roll/: a dry run must leave the archive as it was.
        if db.db_path(archive).is_file():
            return Report("already")
        if not is_legacy(archive):
            raise ValueError(str(Storage.NOTHING_TO_MIGRATE))
        source = legacy.read_legacy(archive)
        report = _report(source)
        if not report.errors:
            with tempfile.TemporaryDirectory() as tmp:
                conn = db.create(Path(tmp) / db.DB_NAME)
                try:
                    report.errors = _fill(conn, source)
                finally:
                    conn.close()
        report.status = "blocked" if report.errors else "dry_run"
        return report

    with archive_lock(archive):
        if db.db_path(archive).is_file():
            return Report("already")
        if not is_legacy(archive):
            raise ValueError(str(Storage.NOTHING_TO_MIGRATE))
        source = legacy.read_legacy(archive)
        report = _report(source)
        if report.errors:
            report.status = "blocked"
            return report

        def build(conn):
            report.errors = _fill(conn, source)
            if report.errors:
                raise _Blocked

        try:
            _publish(archive, build)
        except _Blocked:
            report.status = "blocked"
            return report
        report.status = "migrated"
        return report


def import_archive(archive: Path, folder: Path) -> int:
    """Load an export into an empty database. Returns the number of rolls."""
    source = legacy.read_export(folder)
    if source.errors:
        raise ValueError("\n".join(source.errors))
    conn = db.connect(archive)
    try:
        with transaction(conn):
            tables = ("rolls", "stock", *legacy.KINDS)
            if any(
                conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in tables
            ):
                raise ValueError(str(Storage.IMPORT_NOT_EMPTY))
            problems = _fill(conn, source)
            if problems:
                raise ValueError("\n".join(problems))
    finally:
        conn.close()
    return len(source.rolls)


def export_archive(archive: Path, target: Path | None = None) -> Path:
    target = target or archive / ".roll" / f"export-{_stamp()}"
    if target.exists():
        raise ValueError(str(Storage.TARGET_EXISTS).format(path=target))
    partial = target.with_name(f".{target.name}.partial")
    conn = db.connect(archive)
    try:
        legacy.export(conn, partial)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    finally:
        conn.close()
    os.rename(partial, target)
    return target


def backup(archive: Path) -> Path:
    folder = archive / ".roll" / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"roll-{_stamp()}-v{db.LATEST}.db"
    partial = folder / f".{target.name}.partial"
    source = db.connect(archive)
    try:
        copy = sqlite3.connect(partial)
        try:
            source.backup(copy)
        finally:
            copy.close()
    finally:
        source.close()
    os.replace(partial, target)
    return target


class _Blocked(Exception):
    pass


def _fill(conn, source) -> list[str]:
    """Write and verify in one transaction. Returns problems after rolling back."""
    try:
        with transaction(conn):
            legacy.write(conn, source)
            problems = legacy.verify(conn, source)
            if problems:
                raise _Blocked
    except _Blocked:
        return problems
    except (ValueError, LookupError, sqlite3.IntegrityError) as exc:
        return [str(exc)]
    return []


def _publish(archive: Path, build) -> bool:
    """Build roll.db.tmp and publish it as roll.db. Call under the archive lock."""
    final = db.db_path(archive)
    tmp = final.with_name(TMP_NAME)
    journal = final.with_name(f"{TMP_NAME}-journal")
    try:
        tmp.unlink(missing_ok=True)  # left by a process that died
        journal.unlink(missing_ok=True)
        conn = db.create(tmp)
        try:
            build(conn)
        finally:
            conn.close()
        if final.exists():
            return False
        os.replace(tmp, final)
        return True
    finally:
        tmp.unlink(missing_ok=True)
        journal.unlink(missing_ok=True)


def _report(source) -> Report:
    return Report("", source.counts(), source.notices, list(source.errors))


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")
