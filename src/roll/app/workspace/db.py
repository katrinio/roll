"""SQLite access for one archive: connections, transactions and schema."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from roll.messages import Storage

DB_NAME = "roll.db"


def db_path(archive: Path) -> Path:
    return archive / ".roll" / DB_NAME


def migrations() -> list[tuple[int, str]]:
    schema = files("roll.app.workspace") / "schema"
    return sorted(
        (int(item.name[:4]), item.read_text(encoding="utf-8"))
        for item in schema.iterdir()
        if item.name.endswith(".sql")
    )


LATEST = migrations()[-1][0]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _open(path: Path, mode: str) -> sqlite3.Connection:
    # isolation_level=None: transactions are explicit, see transaction().
    conn = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode={mode}", uri=True, isolation_level=None
    )
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def create(path: Path) -> sqlite3.Connection:
    """Build a new database at path. Only init and migrate call this."""
    conn = _open(path, "rwc")
    upgrade(conn)
    return conn


def connect(archive: Path) -> sqlite3.Connection:
    """Open the archive database. Never creates one."""
    path = db_path(archive)
    if not path.is_file():
        raise FileNotFoundError(str(Storage.DB_MISSING).format(path=path))
    conn = _open(path, "rw")
    conn.execute(
        "PRAGMA journal_mode = WAL"
    )  # stays on the default journal if unsupported
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != LATEST:
        conn.close()
        raise ValueError(str(Storage.DB_VERSION).format(version=version))
    return conn


def upgrade(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, sql in migrations():
        if version <= current:
            continue
        try:
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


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
