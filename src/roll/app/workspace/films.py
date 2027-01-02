"""Films: a name, an advertised ISO or ISO range and a format, shown as one label."""

import re
import sqlite3

from roll.app.workspace import dictionaries
from roll.messages import Storage

# Extend here: the database keeps any non-empty format.
FORMATS = ("35mm", "120", "220", "4×5", "5×7", "8×10")
SEPARATOR = " · "
# How every list shows a film: "Kodak Portra · ISO 400 · 120", or only the parts it has.
LABEL = (
    "f.name || coalesce(' · ISO ' || f.iso_min "
    "|| CASE WHEN f.iso_max > f.iso_min THEN '–' || f.iso_max ELSE '' END, '') "
    "|| coalesce(' · ' || f.format, '')"
)
Iso = tuple[int, int]  # the lowest and the highest value; equal for a film with one
# What ref() takes: an id or a checked new film, both from pick(), or a label.
Film = int | tuple[str, Iso | None, str | None] | str


def parse_iso(text) -> Iso:
    """One value or a range as a person types it: 200, 100-400 or 100 – 400."""
    found = re.fullmatch(r"\s*([0-9]{1,9})\s*(?:[-–]\s*([0-9]{1,9})\s*)?", str(text))
    if found:
        low, high = int(found[1]), int(found[2] or found[1])
        if 0 < low <= high:
            return low, high
    raise ValueError(str(Storage.FILM_ISO_INVALID))


def iso_text(iso: Iso) -> str:
    low, high = iso
    return str(low) if low == high else f"{low}–{high}"


def label(name: str, iso: Iso | None, format: str | None) -> str:
    return SEPARATOR.join(
        [name]
        + ([f"ISO {iso_text(iso)}"] if iso else [])
        + ([format] if format else [])
    )


def key(name: str, iso: Iso | None, format: str | None) -> str:
    return "\x1f".join(
        (dictionaries.key(name), iso_text(iso) if iso else "", format or "")
    )


def fold(text: str) -> str:
    """A label as it is compared: a typed hyphen finds the dash of an ISO range."""
    return re.sub(
        r"( · iso [0-9]+) ?[-–] ?(?=[0-9]+(?: · |$))", r"\1–", dictionaries.key(text)
    )


def check(
    name: str, iso, format, *, existing=None
) -> tuple[str, Iso | None, str | None]:
    """New films need all three parts. A correction may keep a missing legacy value."""
    name = dictionaries.clean("films", name)
    if SEPARATOR.strip() in name:
        raise ValueError(str(Storage.FILM_NAME_INVALID))
    if existing and existing["iso"] is None and iso in ("", None):
        iso = None
    else:
        iso = parse_iso("" if iso is None else iso)
    format = str(format or "").strip().replace("x", "×")
    if existing and existing["format"] is None and not format:
        format = None
    elif format not in FORMATS:
        raise ValueError(
            str(Storage.FILM_FORMAT_INVALID).format(formats=", ".join(FORMATS))
        )
    return name, iso, format


def labels(conn: sqlite3.Connection) -> list[str]:
    return [film["label"] for film in items(conn)]


def items(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT f.id, f.name, f.iso_min, f.iso_max, f.format, "
        f"{LABEL} FROM films f ORDER BY key"
    )
    return [
        dict(
            id=id,
            name=name,
            iso=iso_text((low, high)) if low else None,  # as it is shown
            format=format,
            label=text,
        )
        for id, name, low, high, format, text in rows
    ]


def find(conn: sqlite3.Connection, text: str) -> int | None:
    """The film shown with this label, case, spacing and the dash of a range ignored."""
    wanted = fold(text)
    for film_id, shown in conn.execute(f"SELECT f.id, {LABEL} FROM films f"):
        if fold(shown) == wanted:
            return film_id
    return None


def pick(conn: sqlite3.Connection, film: str, iso=None, format=None):
    """A film chosen in a form: the id of an existing label, or a new film checked but
    not yet stored. The roll or stock that uses it stores it, so a failed save leaves no
    film behind."""
    if iso in (None, "") and format in (None, ""):
        found = find(conn, film)
        if found is None:
            raise ValueError(
                str(Storage.FILM_DETAILS_REQUIRED).format(film=film.strip())
            )
        return found
    return check(film, iso, format)


def ref(conn: sqlite3.Connection, film) -> int:
    """The id for what pick() returned, or for a label. Call inside a transaction."""
    if isinstance(film, int):
        return film
    if isinstance(film, tuple):
        return _ensure(conn, *film)
    return resolve(conn, film)


def resolve(conn: sqlite3.Connection, text: str) -> int:
    """A film from an export, an older archive or a command line: found by label, else
    created from it. Only a label this module wrote yields ISO and format; a plain name
    stays a name. Call inside a transaction."""
    found = find(conn, text)
    if found is not None:
        return found
    name, iso, format = _parse(dictionaries.clean("films", text))
    return _ensure(conn, name, iso, format)


def _parse(text):
    name, iso, format = text, None, None
    head, separator, tail = name.rpartition(SEPARATOR)
    if separator and tail in FORMATS:
        name, format = head, tail
    head, separator, tail = name.rpartition(SEPARATOR)
    if separator and tail.startswith("ISO "):
        try:
            found = parse_iso(tail[4:])
        except ValueError:
            return name, None, format
        if iso_text(found) == tail[4:]:
            name, iso = head, found
    return name, iso, format


def _ensure(conn, name, iso, format):
    row = conn.execute(
        "SELECT id FROM films WHERE key = ?", (key(name, iso, format),)
    ).fetchone()
    if row:
        return row[0]
    return conn.execute(
        "INSERT INTO films (name, iso_min, iso_max, format, key) VALUES (?, ?, ?, ?, ?)",
        (name, *(iso or (None, None)), format, key(name, iso, format)),
    ).lastrowid
