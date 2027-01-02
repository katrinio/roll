"""Dictionary values for films, cameras, mounts, keywords and features."""

import sqlite3
import unicodedata

from roll.app.workspace.db import inserted, transaction
from roll.messages import Storage

# Every column that references each kind. Table names come only from here.
REFERENCES = {
    "films": [("rolls", "film_id"), ("stock", "film_id")],
    "cameras": [("rolls", "camera_id")],
    "mounts": [
        ("cameras", "mount_id"),
        ("lenses", "mount_id"),
        ("adapters", "lens_mount_id"),
        ("adapters", "camera_mount_id"),
    ],
    "keywords": [("roll_keywords", "keyword_id")],
    "features": [("roll_features", "feature_id")],
}


def clean(kind: str, value: str) -> str:
    _check(kind)
    value = unicodedata.normalize("NFC", str(value)).strip()
    if not value:
        raise ValueError(str(Storage.VALUE_REQUIRED).format(field=kind))
    return value.upper() if kind == "keywords" else value


def key(value: str) -> str:
    # NOCASE in SQLite folds ASCII only; casefold also covers Cyrillic.
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def find(conn: sqlite3.Connection, kind: str, value: str) -> int | None:
    if kind == "films":
        return _films().find(conn, value)
    row = conn.execute(
        f"SELECT id FROM {kind} WHERE key = ?", (key(clean(kind, value)),)
    ).fetchone()
    return row[0] if row else None


def ensure(conn: sqlite3.Connection, kind: str, value: str) -> int:
    """Return the id of value, creating it. Call inside a transaction."""
    if kind == "films":
        return _films().resolve(conn, value)
    name = clean(kind, value)
    found = find(conn, kind, name)
    if found is not None:
        return found
    return inserted(
        conn.execute(f"INSERT INTO {kind} (name, key) VALUES (?, ?)", (name, key(name)))
    )


class Choices:
    """A dictionary as prompts see it. A new value is stored later, with the roll or stock that uses it."""

    def __init__(self, conn: sqlite3.Connection, kind: str):
        _check(kind)
        self.conn, self.kind = conn, kind

    def read(self) -> list[str]:
        return values(self.conn, self.kind)

    def add(self, value: str) -> str:
        return clean(self.kind, value)


def values(conn: sqlite3.Connection, kind: str) -> list[str]:
    _check(kind)
    if kind == "films":
        return _films().labels(conn)
    return [row[0] for row in conn.execute(f"SELECT name FROM {kind} ORDER BY key")]


def rename(conn: sqlite3.Connection, kind: str, old: str, new: str) -> None:
    with transaction(conn):
        source = _require(conn, kind, old)
        name = clean(kind, new)
        new_key = key(name)
        if kind == "films":  # a film keeps its ISO and format
            if _films().SEPARATOR.strip() in name:
                raise ValueError(str(Storage.FILM_NAME_INVALID))
            low, high, format = conn.execute(
                "SELECT iso_min, iso_max, format FROM films WHERE id = ?", (source,)
            ).fetchone()
            new_key = _films().key(name, (low, high) if low else None, format)
        found = conn.execute(
            f"SELECT id FROM {kind} WHERE key = ?", (new_key,)
        ).fetchone()
        if found and found[0] != source:
            raise ValueError(str(Storage.VALUE_EXISTS).format(value=name))
        conn.execute(
            f"UPDATE {kind} SET name = ?, key = ? WHERE id = ?",
            (name, new_key, source),
        )


def merge(conn: sqlite3.Connection, kind: str, source: str, target: str) -> None:
    """Move every link from source to target, then delete source."""
    with transaction(conn):
        old, new = _require(conn, kind, source), _require(conn, kind, target)
        if old == new:
            return
        for table, column in REFERENCES[kind]:
            if table.startswith("roll_"):
                conn.execute(
                    f"INSERT OR IGNORE INTO {table} (roll_id, {column}) "
                    f"SELECT roll_id, ? FROM {table} WHERE {column} = ?",
                    (new, old),
                )
                conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (old,))
            else:
                try:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                        (new, old),
                    )
                except sqlite3.IntegrityError:  # only an adapter's two mounts can clash
                    raise ValueError(
                        str(Storage.MOUNT_MERGE_ADAPTER).format(
                            source=source, target=target
                        )
                    ) from None
        conn.execute(f"DELETE FROM {kind} WHERE id = ?", (old,))


def _require(conn, kind, value):
    found = find(conn, kind, value)
    if found is None:
        raise LookupError(str(Storage.VALUE_MISSING).format(value=value))
    return found


def _films():
    from roll.app.workspace import films  # films builds on this module

    return films


def _check(kind):
    if kind not in REFERENCES:
        raise ValueError(f"Unknown dictionary: {kind}")
