"""SQLite access for one archive: connections, transactions and schema."""

import logging
import os
import sqlite3
from time import monotonic, sleep
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from roll.messages import Storage

log = logging.getLogger(__name__)
DB_NAME = "roll.db"


def db_path(archive: Path) -> Path:
    return archive / ".roll" / DB_NAME


def migrations(schema: str = "schema") -> list[tuple[int, str]]:
    return sorted(
        (int(item.name[:4]), item.read_text(encoding="utf-8"))
        for item in (files("roll.app.workspace") / schema).iterdir()
        if item.name.endswith(".sql")
    )


LATEST = migrations()[-1][0]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def inserted(cursor: sqlite3.Cursor) -> int:
    """The id of the row that an INSERT has just added."""
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _open(path: Path, mode: str) -> sqlite3.Connection:
    # isolation_level=None: transactions are explicit, see transaction().
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}", uri=True, isolation_level=None
    )
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def create(path: Path) -> sqlite3.Connection:
    """Build a new archive database at path. Only init and migrate call this."""
    conn = _open(path, "rwc")
    upgrade(conn)
    return conn


def connect(archive: Path) -> sqlite3.Connection:
    """Open the archive database, upgrading an older schema first. Never creates one."""
    path = db_path(archive)
    if not path.is_file():
        raise FileNotFoundError(str(Storage.DB_MISSING).format(path=path))
    conn = _open(path, "rw")
    try:
        # Concurrent journal-mode transitions can bypass SQLite's busy handler.
        deadline = monotonic() + 5
        while True:
            try:
                conn.execute("PRAGMA journal_mode = WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if (
                    exc.sqlite_errorcode != sqlite3.SQLITE_BUSY
                    or monotonic() >= deadline
                ):
                    raise
                sleep(0.01)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > LATEST:
            raise ValueError(str(Storage.DB_VERSION).format(version=version))
        if version < LATEST:
            copy = backup(conn, path, version)
            upgrade(conn, archive=archive)
            log_upgrade("catalog", version, LATEST, copy)
    except BaseException:
        conn.close()
        raise
    return conn


def upgrade(
    conn: sqlite3.Connection, schema: str = "schema", archive: Path | None = None
) -> None:
    """Apply each pending migration in its own transaction. Safe to run again or in parallel.

    archive is the folder of an existing database: version 5 looks for contact sheets there."""
    for version, sql in migrations(schema):
        # BEGIN IMMEDIATE lets one process at a time check the version and migrate.
        with transaction(conn):
            if conn.execute("PRAGMA user_version").fetchone()[0] >= version:
                continue
            for statement in _statements(sql):
                conn.execute(statement)
            if (schema, version) == ("schema", 4):
                from roll.app.workspace.equipment import normalize_lenses

                normalize_lenses(conn)
            if (schema, version) == ("schema", 5) and archive:
                from roll.app.workspace.statuses import from_processed

                for roll_id, scans_dir in conn.execute(
                    "SELECT id, scans_dir FROM rolls WHERE status = 'processing'"
                ).fetchall():
                    conn.execute(
                        "UPDATE rolls SET status = ? WHERE id = ?",
                        (from_processed(archive, roll_id, scans_dir), roll_id),
                    )
            conn.execute(f"PRAGMA user_version = {version}")


def log_upgrade(database: str, old: int, new: int, copy: Path) -> None:
    """The CLI shows this record to its user, see helpers.output.show_upgrades."""
    log.info(
        "Database upgraded",
        extra={"database": database, "old": old, "new": new, "copy": str(copy)},
    )


def _statements(sql: str):
    # executescript() would commit first, outside the transaction that checks the version.
    statement = ""
    for line in sql.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
    if statement.strip() and not all(
        line.lstrip().startswith("--") or not line.strip()
        for line in statement.splitlines()
    ):
        raise ValueError(f"Incomplete SQL statement: {statement.strip()}")


def backup(conn: sqlite3.Connection, path: Path, version: int) -> Path:
    """Copy the open database into backups/ next to it: for rl backup and before a migration."""
    folder = path.parent / "backups"
    folder.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = folder / f"{path.stem}-{stamp}-v{version}.db"
    partial = folder / f".{target.name}.partial"
    try:
        # Only the owner may read a copy: auth.db names people.
        os.close(os.open(partial, os.O_CREAT | os.O_EXCL, 0o600))
        with closing(sqlite3.connect(partial)) as copy:
            conn.backup(copy)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Commit on success, roll back on error. Nests through savepoints."""
    if conn.in_transaction:
        conn.execute("SAVEPOINT nested")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK TO nested")
            conn.execute("RELEASE nested")
            raise
        conn.execute("RELEASE nested")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
