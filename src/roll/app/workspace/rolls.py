"""Rolls: one exposed film each, identified by a UUID."""

import hashlib
import re
import sqlite3
import tomllib
import uuid
from collections import defaultdict
from dataclasses import dataclass, fields
from datetime import date
from typing import Any

from roll.app.workspace import dictionaries, equipment, films, stock
from roll.app.workspace.db import now, transaction
from roll.app.workspace.statuses import STAGES, VALID_STATUSES, allowed
from roll.messages import Storage

OPTIONAL = ("name", "comment")
DEFAULT_UNKNOWN = ("original_source", "digital_copy", "original_status")
TERMS = {kind: dictionaries.REFERENCES[kind][0] for kind in ("keywords", "features")}


class FilmSaved(ValueError):
    """The corrected film is saved already: the edit joins two films and must be confirmed."""

    def __init__(self, film: str):
        super().__init__(f"“{film}” is already a saved film. Confirm to join it.")
        self.film = film


class StatusChanged(ValueError):
    """The status changed since it was shown."""


class Repeated(Exception):
    """The same request came again. roll is what the first one saved."""

    def __init__(self, roll):
        super().__init__(roll.id)
        self.roll = roll


class RequestReused(ValueError):
    """Another request came with the id of one that saved roll."""

    def __init__(self, roll):
        super().__init__(str(Storage.REQUEST_REUSED))
        self.roll = roll


@dataclass(frozen=True)
class Roll:
    id: str
    name: str | None
    status: str
    film: str
    camera: str
    loaded_at: str
    comment: str | None
    scans_dir: str | None
    original_source: str
    digital_copy: str
    original_status: str
    extra: str
    created_at: str
    updated_at: str
    failed_from: str | None  # None on a failed roll: not known
    failed_comment: str | None
    exposure_index: int | None  # chosen by the photographer, not the ISO of the film
    keywords: list[str]
    features: list[str]
    lenses: list[str]  # labels, see equipment.LABEL


SELECT = (
    f"SELECT r.id, r.name, r.status, {films.LABEL}, c.name, r.loaded_at, r.comment, r.scans_dir, "
    "r.original_source, r.digital_copy, r.original_status, r.extra, r.created_at, r.updated_at, "
    "r.failed_from, r.failed_comment, r.exposure_index "
    "FROM rolls r JOIN films f ON f.id = r.film_id JOIN cameras c ON c.id = r.camera_id"
)
# An archive can hold an exposure_index of its own from before version 6. It stays in extra.
KNOWN_FIELDS = {field.name for field in fields(Roll)} | {"film", "camera"}
KNOWN_FIELDS -= {"exposure_index"}


def new_id(conn: sqlite3.Connection, request: uuid.UUID | None, content: bytes) -> str:
    """The id of the roll that a request is about to create, in the same transaction.

    A page sends a request again when the answer was lost. 24 characters of the id come from
    the request and the last 12 are the digest of its content, so the roll itself tells a
    repeat from a request that changed meanwhile."""
    if request is None:
        return str(uuid.uuid4())
    start = str(request)[:24]
    wanted = start + hashlib.sha256(content).hexdigest()[:12]
    row = conn.execute(
        "SELECT id FROM rolls WHERE substr(id, 1, 24) = ?", (start,)
    ).fetchone()
    if row is None:
        return wanted
    roll = get(conn, row[0])
    raise Repeated(roll) if roll.id == wanted else RequestReused(roll)


def create(
    conn: sqlite3.Connection,
    *,
    film,  # a label, or what films.pick() returned
    camera: str,
    loaded_at: str,
    status: str = "loaded",
    keywords=(),
    features=(),
    lenses=(),
    scans_dir: str | None = None,
    extra: str = "",
    roll_id: str | None = None,
    created_at: str | None = None,
    updated_at: str | None = None,
    failed_from: str | None = None,
    failed_comment: str | None = None,
    exposure_index: int | str | None = None,
    **text: str | None,
) -> Roll:
    """Insert a roll. Migration and import pass roll_id, timestamps and extra."""
    if status not in VALID_STATUSES:
        raise ValueError(
            str(Storage.STATUS_INVALID).format(
                status=status, valid=", ".join(VALID_STATUSES)
            )
        )
    texts = [
        _text(field, text.pop(field, None)) for field in OPTIONAL + DEFAULT_UNKNOWN
    ]
    if text:
        raise TypeError(f"Unknown roll fields: {', '.join(text)}")
    roll_id = roll_id or str(uuid.uuid4())
    created_at = created_at or now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, scans_dir, extra, "
            "created_at, updated_at, failed_from, failed_comment, exposure_index, name, "
            "comment, original_source, digital_copy, original_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                roll_id,
                status,
                films.ref(conn, film),
                dictionaries.ensure(conn, "cameras", camera),
                _date(loaded_at),
                scans_dir,
                _extra(extra),
                created_at,
                updated_at or created_at,
                failed_from,
                _text("comment", failed_comment),
                _exposure(exposure_index),
                *texts,
            ),
        )
        _link(conn, roll_id, "keywords", keywords)
        _link(conn, roll_id, "features", features)
        _link_lenses(conn, roll_id, lenses)
        return get(conn, roll_id)


def load_from_stock(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    camera: str,
    loaded_at: str,
    comment: str | None = None,
    **values,
) -> Roll:
    """Take one film from a stock position and create a roll in one transaction: a loaded
    one, or an archived one when its contact sheet is imported."""
    with transaction(conn):
        item = stock.take(conn, item_id)
        return create(
            conn,
            film=item.film,
            camera=camera,
            loaded_at=loaded_at,
            comment=item.comment if comment is None else comment,
            **values,
        )


def get(conn: sqlite3.Connection, roll_id: str) -> Roll:
    found = _select(conn, " WHERE r.id = ?", (roll_id,))
    if not found:
        raise LookupError(str(Storage.ROLL_NOT_FOUND))
    return found[0]


def list_all(conn: sqlite3.Connection) -> list[Roll]:
    return _select(conn)


def by_folder(conn: sqlite3.Connection, scans_dir: str) -> Roll | None:
    found = _select(conn, " WHERE r.scans_dir = ?", (scans_dir,))
    return found[0] if found else None


def label(roll: Roll) -> str:
    """How a roll is shown in lists: its name, else its folder, else date, film and camera."""
    return (
        roll.name or roll.scans_dir or f"{roll.loaded_at} · {roll.film} · {roll.camera}"
    )


def update(
    conn: sqlite3.Connection, roll_id: str, **changes: films.Film | None
) -> Roll:
    """Change film, camera, loaded_at, exposure_index, name, comment or the original_* fields."""
    with transaction(conn):
        get(conn, roll_id)
        values = {}
        for field, value in changes.items():
            if field == "film":
                values["film_id"] = films.ref(conn, value)
            elif field == "camera":
                values["camera_id"] = dictionaries.ensure(conn, "cameras", str(value))
            elif field == "loaded_at":
                values[field] = _date(value)
            elif field == "exposure_index":
                values[field] = _exposure(value)
            elif field in OPTIONAL + DEFAULT_UNKNOWN:
                values[field] = _text(field, value)
            else:
                raise TypeError(f"Unknown roll field: {field}")
        _touch(conn, roll_id, values)
        return get(conn, roll_id)


def delete(conn: sqlite3.Connection, roll_id: str):
    with transaction(conn):
        get(conn, roll_id)
        conn.execute("DELETE FROM rolls WHERE id = ?", (roll_id,))


def correct_film(
    conn: sqlite3.Connection,
    previous: str,
    details: tuple[str, int | str | None, str | None] | None,
    *,
    stock_id: int | None,
    roll_id: str | None,
    expected: int | None,
    everywhere: tuple[int, int] | None,
    changes: dict,
    merge: str | None = None,
) -> list[Roll]:
    """Change one position or roll, or all uses of the film the user confirmed.

    merge is the saved film, by its label, that the user agreed to join."""
    with transaction(conn):
        positions = [item for item in stock.items(conn) if item.film == previous]
        records = [roll for roll in list_all(conn) if roll.film == previous]
        selected = [item for item in positions if item.id == stock_id]
        chosen = [roll for roll in records if roll.id == roll_id]
        if len(selected) + len(chosen) != 1:
            raise StatusChanged("The film changed. Check the fridge and try again.")
        if selected:
            stock.check_quantity(selected[0], expected)
            if "quantity" in changes:
                stock.set_quantity(conn, selected[0].id, changes["quantity"], expected)
            if "comment" in changes:
                stock.set_comment(conn, selected[0].id, changes["comment"])
            if changes:
                selected[0] = stock.get(conn, selected[0].id)
                positions = [selected[0] if p.id == stock_id else p for p in positions]
        elif changes:
            update(conn, chosen[0].id, **changes)
        if details is None:
            return []
        if everywhere is not None:
            if everywhere != (len(positions), len(records)):
                raise StatusChanged(
                    "The film is used elsewhere now. Check and try again."
                )
            selected, chosen = positions, records

        saved = {film["id"]: film for film in films.items(conn)}
        current = next(f for f in saved.values() if f["label"] == previous)
        source = current["id"]
        film = films.check(*details, existing=current)
        target = films.ref(conn, film)
        joined = (
            saved[target]["label"] if target in saved and target != source else None
        )
        if joined != merge:
            if joined:
                raise FilmSaved(joined)
            raise StatusChanged("The film changed. Check the fridge and try again.")
        if source == target:
            if films.label(*film) != previous:
                if len(positions) + len(records) > 1 and everywhere is None:
                    raise ValueError(
                        "To change capitalization, choose all uses of this film."
                    )
                dictionaries.rename(conn, "films", previous, film[0])
        else:
            for item in selected:
                stock.delete(conn, item.id, item.quantity, item.quantity)
                stock.add(
                    conn,
                    target,
                    item.quantity,
                    item.comment,
                    item.failed,
                    item.failed_comment,
                )
            for roll in chosen:
                update(conn, roll.id, film=target)
            if len(selected) == len(positions) and len(chosen) == len(records):
                conn.execute("DELETE FROM films WHERE id = ?", (source,))
        return [get(conn, roll.id) for roll in chosen]


def set_status(
    conn: sqlite3.Connection,
    roll_id: str,
    status: str,
    *,
    expected: str | None = None,
    failed_comment: str | None = None,
) -> Roll:
    """Move a roll along the lifecycle. Scans, sheet, note and stock stay as they are.

    expected is the status the user saw. failed_comment says why a roll failed; leaving
    failed drops it."""
    with transaction(conn):
        roll = get(conn, roll_id)
        if expected is not None and roll.status != expected:
            raise StatusChanged(
                str(Storage.STATUS_MEANWHILE).format(status=roll.status)
            )
        if status not in allowed(roll.status, roll.failed_from):
            raise ValueError(
                str(Storage.STATUS_CHANGE).format(old=roll.status, new=status)
            )
        failed = status == "failed"
        values = {
            "status": status,
            "failed_from": roll.status if failed else None,
            "failed_comment": _text("comment", failed_comment) if failed else None,
        }
        _touch(conn, roll_id, values)
        return get(conn, roll_id)


def finish(conn: sqlite3.Connection, roll_id: str) -> tuple[Roll, list]:
    """The user added a contact sheet: go on to archived, stage by stage. Failed stays.

    Returns the roll and the (from, to) pairs it went through."""
    steps = []
    with transaction(conn):
        roll = get(conn, roll_id)
        while roll.status in STAGES[:-1]:
            old = roll.status
            roll = set_status(conn, roll_id, STAGES[STAGES.index(old) + 1])
            steps.append((old, roll.status))
        return roll, steps


def add_terms(conn: sqlite3.Connection, roll_id: str, kind: str, values) -> Roll:
    with transaction(conn):
        get(conn, roll_id)
        _link(conn, roll_id, kind, values)
        _touch(conn, roll_id, {})
        return get(conn, roll_id)


def remove_terms(conn: sqlite3.Connection, roll_id: str, kind: str, values) -> Roll:
    table, column = TERMS[kind]
    with transaction(conn):
        get(conn, roll_id)
        for value in values:
            term = dictionaries.find(conn, kind, value)
            conn.execute(
                f"DELETE FROM {table} WHERE roll_id = ? AND {column} = ?",
                (roll_id, term),
            )
        _touch(conn, roll_id, {})
        return get(conn, roll_id)


def set_lenses(conn: sqlite3.Connection, roll_id: str, labels) -> Roll:
    """Replace the lenses of a roll. Any lens can be chosen, whatever the camera."""
    with transaction(conn):
        get(conn, roll_id)
        conn.execute("DELETE FROM roll_lenses WHERE roll_id = ?", (roll_id,))
        _link_lenses(conn, roll_id, labels)
        _touch(conn, roll_id, {})
        return get(conn, roll_id)


def _select(conn, where="", params=()):
    rows = conn.execute(
        SELECT + where + " ORDER BY r.loaded_at DESC, r.created_at DESC", params
    ).fetchall()
    # Any: after *row mypy cannot tell which fields of Roll the lists are for.
    terms: defaultdict[str, dict[str, Any]] = defaultdict(
        lambda: {kind: [] for kind in (*TERMS, "lenses")}
    )
    for kind, (table, column) in TERMS.items():
        query = (
            f"SELECT l.roll_id, t.name FROM {table} l JOIN {kind} t ON t.id = l.{column}"
            + (" WHERE l.roll_id = ?" if where else "")
            + " ORDER BY t.key"
        )
        for roll_id, name in conn.execute(query, params):
            terms[roll_id][kind].append(name)
    query = (
        f"SELECT rl.roll_id, {equipment.LABEL} FROM roll_lenses rl "
        "JOIN lenses l ON l.id = rl.lens_id"
        + (" WHERE rl.roll_id = ?" if where else "")
        + " ORDER BY l.key"
    )
    for roll_id, label in conn.execute(query, params):
        terms[roll_id]["lenses"].append(label)
    return [Roll(*row, **terms[row[0]]) for row in rows]


def _link(conn, roll_id, kind, values):
    table, column = TERMS[kind]
    for value in values:
        conn.execute(
            f"INSERT OR IGNORE INTO {table} (roll_id, {column}) VALUES (?, ?)",
            (roll_id, dictionaries.ensure(conn, kind, value)),
        )


def _link_lenses(conn, roll_id, labels):
    for label in labels:
        conn.execute(
            "INSERT OR IGNORE INTO roll_lenses (roll_id, lens_id) VALUES (?, ?)",
            (roll_id, equipment.resolve_lens(conn, label)),
        )


def _touch(conn, roll_id, values):
    values = {**values, "updated_at": now()}
    conn.execute(
        f"UPDATE rolls SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?",
        (*values.values(), roll_id),
    )


def _date(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except TypeError, ValueError:
        pass
    raise ValueError(str(Storage.DATE_INVALID))


def _exposure(value):
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"[0-9]{1,9}", text) and int(text):
        return int(text)
    raise ValueError(str(Storage.EXPOSURE_INVALID))


def _text(field, value):
    value = (value or "").strip()
    if field in OPTIONAL:
        return value or None
    return value or "unknown"


def _extra(text):
    # Unknown TOML keys, kept as TOML so dates and floats keep their types.
    for name in tomllib.loads(text):
        if name in KNOWN_FIELDS:
            raise ValueError(str(Storage.EXTRA_FIELD).format(field=name))
    return text
