"""Equipment: cameras with their lens type and mount, lenses, adapters and mounts."""

import re
import sqlite3
import unicodedata

from roll.app.workspace import dictionaries
from roll.app.workspace.db import inserted, transaction
from roll.messages import Storage

SEPARATOR = " · "
# How every list shows a lens: "Helios-44-2 · 58mm · f/2", or only the parts it has.
LABEL = "l.name || coalesce(' · ' || l.focal, '') || coalesce(' · ' || l.aperture, '')"
# The mounts of each kind, and where rolls refer to it. Table names come only from here.
MOUNTS = {
    "cameras": ("mount_id",),
    "lenses": ("mount_id",),
    "adapters": ("lens_mount_id", "camera_mount_id"),
}
ROLLS = {"cameras": ("rolls", "camera_id"), "lenses": ("roll_lenses", "lens_id")}
NUMBER = r"\d+(?:[.,]\d+)?"
DASH = r"\s*[-\u2010-\u2015\u2212]\s*"  # a hyphen, any dash or a minus
FOCAL = re.compile(rf"({NUMBER})(?:\s*mm)?(?:{DASH}({NUMBER})\s*(?:mm)?)?", re.I)
F = r"(?:f\s*/?\s*)?"
APERTURE = re.compile(rf"{F}({NUMBER})(?:{DASH}{F}({NUMBER}))?", re.I)


def focal(value) -> str | None:
    """50 and 50 mm become 50mm; 28–70 becomes 28-70mm. Anything else stays as typed.
    The stored form is easy to type in a search; the web shows it as 28–70 mm."""
    value = _text(value)
    found = FOCAL.fullmatch(value or "")
    return f"{_range(found)}mm" if found else value


def aperture(value) -> str | None:
    """1,4, f1.4 and f/1.4 become f/1.4; 3.5–4.5 becomes f/3.5-4.5. Anything else stays
    as typed."""
    value = _text(value)
    found = APERTURE.fullmatch(value or "")
    return f"f/{_range(found)}" if found else value


def _range(found: re.Match) -> str:
    return "-".join(part.replace(",", ".") for part in found.groups() if part)


def lens_label(name: str, focal: str | None, aperture: str | None) -> str:
    return SEPARATOR.join(part for part in (name, focal, aperture) if part)


def parse(text: str) -> tuple[str, str | None, str | None]:
    """Name, focal length and aperture of a lens label. Only a focal length ending in mm
    and an aperture starting with f count; the rest is the name."""
    name, lens_focal, lens_aperture = _required(text), None, None
    head, separator, tail = name.rpartition(SEPARATOR)
    if separator and tail[:1].lower() == "f" and APERTURE.fullmatch(tail):
        name, lens_aperture = head, aperture(tail)
    head, separator, tail = name.rpartition(SEPARATOR)
    if separator and tail.lower().endswith("mm") and FOCAL.fullmatch(tail):
        name, lens_focal = head, focal(tail)
    return name, lens_focal, lens_aperture


def lens_key(text: str) -> str:
    return dictionaries.key(lens_label(*parse(text)))


def find_lens(conn: sqlite3.Connection, text: str) -> int | None:
    # As written first: normalize_lenses() can leave a lens whose label folds into another.
    for key in (dictionaries.key(text), lens_key(text)):
        row = conn.execute("SELECT id FROM lenses WHERE key = ?", (key,)).fetchone()
        if row:
            return row[0]
    return None


def resolve_lens(conn: sqlite3.Connection, text: str) -> int:
    """A lens named by its label: found, else created from it. Call inside a transaction.
    Looking up first matters: a free-text part such as 1:2.8 does not parse back."""
    found = find_lens(conn, text)
    return found if found is not None else ensure_lens(conn, *parse(text))


def ensure_lens(
    conn: sqlite3.Connection,
    name: str,
    lens_focal=None,
    lens_aperture=None,
    mount: str | None = None,
    *,
    macro: bool = False,
    comment: str | None = None,
    new: bool = False,
    as_typed: bool = False,
) -> int:
    """The id of this lens, creating it. An existing lens keeps its other fields, or is
    refused when new is set. as_typed is for an import, which ends in normalize_lenses()."""
    name = _lens_name(name)
    if as_typed:
        lens_focal, lens_aperture = _text(lens_focal), _text(lens_aperture)
    else:
        lens_focal, lens_aperture = focal(lens_focal), aperture(lens_aperture)
    key = dictionaries.key(lens_label(name, lens_focal, lens_aperture))
    with transaction(conn):
        row = conn.execute("SELECT id FROM lenses WHERE key = ?", (key,)).fetchone()
        if row and new:
            raise ValueError(
                str(Storage.EQUIPMENT_EXISTS).format(
                    value=lens_label(name, lens_focal, lens_aperture)
                )
            )
        if row:
            return row[0]
        return inserted(
            conn.execute(
                "INSERT INTO lenses (name, focal, aperture, mount_id, key, macro, comment) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    lens_focal,
                    lens_aperture,
                    _mount(conn, mount),
                    key,
                    int(macro),
                    _text(comment),
                ),
            )
        )


def update_lens(
    conn: sqlite3.Connection,
    lens: int,
    name: str,
    lens_focal=None,
    lens_aperture=None,
    mount: str | None = None,
    *,
    with_camera: str | None = None,
    macro: bool = False,
    comment: str | None = None,
) -> None:
    """Replace every field of a lens; its rolls keep it. with_camera makes it fit that
    camera: a camera without a mount takes the lens's one."""
    typed = (_lens_name(name), _text(lens_focal), _text(lens_aperture))
    with transaction(conn):
        row = conn.execute(
            "SELECT l.name, l.focal, l.aperture, l.key, m.name FROM lenses l "
            "LEFT JOIN mounts m ON m.id = l.mount_id WHERE l.id = ?",
            (lens,),
        ).fetchone()
        if row is None:
            raise ValueError(str(Storage.VALUE_MISSING).format(value=name))
        *stored, key, current = row
        # Unchanged details stay: normalize_lenses() may have left them as typed.
        if list(typed) != stored:
            typed = (typed[0], focal(typed[1]), aperture(typed[2]))
            key = dictionaries.key(lens_label(*typed))
            if conn.execute(
                "SELECT 1 FROM lenses WHERE key = ? AND id <> ?", (key, lens)
            ).fetchone():
                raise ValueError(
                    str(Storage.EQUIPMENT_EXISTS).format(value=lens_label(*typed))
                )
        if with_camera:
            mount = camera_mount(conn, with_camera, current)
        conn.execute(
            "UPDATE lenses SET name = ?, focal = ?, aperture = ?, key = ?, "
            "mount_id = ?, macro = ?, comment = ? WHERE id = ?",
            (*typed, key, _mount(conn, mount), int(macro), _text(comment), lens),
        )


def normalize_lenses(conn: sqlite3.Connection) -> None:
    """Rewrite details typed before they had one form. A lens that would become the same
    as another one stays as typed: only the user can tell whether they are one lens."""
    for lens, name, *details in conn.execute(
        "SELECT id, name, focal, aperture FROM lenses ORDER BY id"
    ).fetchall():
        details = focal(details[0]), aperture(details[1])
        conn.execute(
            "UPDATE OR IGNORE lenses SET focal = ?, aperture = ?, key = ? WHERE id = ?",
            (*details, dictionaries.key(lens_label(name, *details)), lens),
        )


def set_camera(
    conn: sqlite3.Connection,
    name: str,
    *,
    interchangeable: bool | None,
    mount: str | None = None,
) -> None:
    """Set a camera's lens type and mount, creating the camera if it is new."""
    with transaction(conn):
        camera_id = dictionaries.ensure(conn, "cameras", name)
        conn.execute(
            "UPDATE cameras SET interchangeable = ?, mount_id = ? WHERE id = ?",
            (
                None if interchangeable is None else int(interchangeable),
                _mount(conn, mount),
                camera_id,
            ),
        )


def save_camera(
    conn: sqlite3.Connection,
    name: str,
    *,
    interchangeable: bool | None = None,
    mount: str | None = None,
    with_camera: str | None = None,
    new: bool = False,
) -> None:
    """Add or change a camera as its form says.

    interchangeable None: the lens type stays as it is. with_camera: it takes the same
    lenses as this one, unless its own lens is fixed. new: an existing camera is refused."""
    with transaction(conn):
        if new and dictionaries.find(conn, "cameras", name):
            raise ValueError(str(Storage.EQUIPMENT_EXISTS).format(value=name))
        if with_camera and interchangeable is not False:
            share_lenses(conn, name, with_camera)
        elif interchangeable is None:
            dictionaries.ensure(conn, "cameras", name)
        else:
            set_camera(
                conn,
                name,
                interchangeable=interchangeable,
                mount=mount if interchangeable else None,
            )


def camera_mount(
    conn: sqlite3.Connection, camera: str, fallback: str | None = None
) -> str:
    """The mount a camera shares with its lenses and with cameras that take the same ones.
    A camera without one takes fallback, else a new mount named after the camera, and
    becomes interchangeable: whoever links a lens to it needs no mount name. A fixed-lens
    camera is refused."""
    with transaction(conn):
        row = conn.execute(
            "SELECT c.id, c.name, c.interchangeable, m.name FROM cameras c "
            "LEFT JOIN mounts m ON m.id = c.mount_id WHERE c.key = ?",
            (dictionaries.key(dictionaries.clean("cameras", camera)),),
        ).fetchone()
        if row is None:
            raise ValueError(str(Storage.VALUE_MISSING).format(value=camera))
        camera_id, name, kind, mount = row
        if kind == 0:
            raise ValueError(str(Storage.CAMERA_FIXED).format(camera=name))
        if mount:
            return mount
        mount_id = _mount(conn, fallback or f"{name} mount")
        conn.execute(
            "UPDATE cameras SET interchangeable = 1, mount_id = ? WHERE id = ?",
            (mount_id, camera_id),
        )
        return conn.execute(
            "SELECT name FROM mounts WHERE id = ?", (mount_id,)
        ).fetchone()[0]


def share_lenses(conn: sqlite3.Connection, camera: str, other: str) -> None:
    """Let a camera, new or not, take the lenses of another one through their mount."""
    with transaction(conn):
        if dictionaries.key(camera) == dictionaries.key(other):
            raise ValueError(str(Storage.CAMERA_SELF))
        own = conn.execute(
            "SELECT m.name FROM cameras c JOIN mounts m ON m.id = c.mount_id "
            "WHERE c.key = ?",
            (dictionaries.key(dictionaries.clean("cameras", camera)),),
        ).fetchone()
        mount = camera_mount(conn, other, own and own[0])
        set_camera(conn, camera, interchangeable=True, mount=mount)


def ensure_adapter(
    conn: sqlite3.Connection,
    lens_mount: str,
    camera_mount: str,
    name: str | None = None,
    *,
    new: bool = False,
) -> int:
    """The id of the adapter with this name, creating it, or refused when new is set. The name defaults to
    "M42 → Nikon F"."""
    with transaction(conn):
        lens_side, camera_side = _mount(conn, lens_mount), _mount(conn, camera_mount)
        if lens_side is None or camera_side is None:
            raise ValueError(str(Storage.VALUE_REQUIRED).format(field="mount"))
        if lens_side == camera_side:
            raise ValueError(str(Storage.ADAPTER_SAME_MOUNT))
        if not _text(name):
            names = dict(conn.execute("SELECT id, name FROM mounts"))
            name = f"{names[lens_side]} → {names[camera_side]}"
        name = _required(name)
        row = conn.execute(
            "SELECT id FROM adapters WHERE key = ?", (dictionaries.key(name),)
        ).fetchone()
        if row and new:
            raise ValueError(str(Storage.EQUIPMENT_EXISTS).format(value=name))
        if row:
            return row[0]
        return inserted(
            conn.execute(
                "INSERT INTO adapters (name, key, lens_mount_id, camera_mount_id) "
                "VALUES (?, ?, ?, ?)",
                (name, dictionaries.key(name), lens_side, camera_side),
            )
        )


def delete(conn: sqlite3.Connection, kind: str, label: str) -> None:
    """Delete a camera, a lens or an adapter that no roll uses. Its mounts go too once
    nothing else has them: the lists offer every mount, and nobody could remove them."""
    with transaction(conn):
        where = "key = ?"
        value: str | int | None = dictionaries.key(label)
        if kind == "lenses":
            where, value = "id = ?", find_lens(conn, label)
        row = conn.execute(
            f"SELECT id, {', '.join(MOUNTS[kind])} FROM {kind} WHERE {where}",
            (value,),
        ).fetchone()
        if row is None:
            raise ValueError(str(Storage.VALUE_MISSING).format(value=label))
        item, *mounts = row
        if kind in ROLLS:
            table, column = ROLLS[kind]
            count = conn.execute(
                f"SELECT count(*) FROM {table} WHERE {column} = ?", (item,)
            ).fetchone()[0]
            if count:
                raise ValueError(
                    str(Storage.EQUIPMENT_USED).format(value=label, count=count)
                )
        conn.execute(f"DELETE FROM {kind} WHERE id = ?", (item,))
        for mount in mounts:
            if not any(
                conn.execute(
                    f"SELECT 1 FROM {table} WHERE {column} = ?", (mount,)
                ).fetchone()
                for table, column in dictionaries.REFERENCES["mounts"]
            ):
                conn.execute("DELETE FROM mounts WHERE id = ?", (mount,))


def cameras(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT c.name, c.interchangeable, m.name FROM cameras c "
        "LEFT JOIN mounts m ON m.id = c.mount_id ORDER BY c.key"
    )
    return [
        dict(
            name=name,
            interchangeable=None if kind is None else bool(kind),
            mount=mount,
        )
        for name, kind, mount in rows
    ]


def lenses(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        f"SELECT l.id, {LABEL}, l.name, l.focal, l.aperture, m.name, l.macro, "
        "l.comment FROM lenses l LEFT JOIN mounts m ON m.id = l.mount_id ORDER BY l.key"
    )
    names = ("id", "label", "name", "focal", "aperture", "mount", "macro", "comment")
    return [
        lens | {"macro": bool(lens["macro"])}
        for lens in (dict(zip(names, row)) for row in rows)
    ]


def adapters(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT a.name, lm.name, cm.name FROM adapters a "
        "JOIN mounts lm ON lm.id = a.lens_mount_id "
        "JOIN mounts cm ON cm.id = a.camera_mount_id ORDER BY a.key"
    )
    return [
        dict(name=name, lens_mount=lens_mount, camera_mount=camera_mount)
        for name, lens_mount, camera_mount in rows
    ]


def fits(conn: sqlite3.Connection, camera: str) -> dict[str, str | None]:
    """The lenses that fit a camera: None when directly, else the adapter's name.
    Lenses that do not fit, or whose mount is unknown, are left out."""
    camera_key = dictionaries.key(dictionaries.clean("cameras", camera))
    rows = conn.execute(
        f"SELECT {LABEL}, NULL FROM lenses l "
        "JOIN cameras c ON c.mount_id = l.mount_id WHERE c.key = ? "
        f"UNION ALL SELECT {LABEL}, a.name FROM lenses l "
        "JOIN adapters a ON a.lens_mount_id = l.mount_id "
        "JOIN cameras c ON c.mount_id = a.camera_mount_id WHERE c.key = ? "
        "ORDER BY 2",
        (camera_key, camera_key),
    )
    found = {}
    for label, adapter in rows:
        if adapter is None or label not in found:
            found[label] = adapter
    return found


def _mount(conn, value):
    return dictionaries.ensure(conn, "mounts", value) if _text(value) else None


def _text(value):
    return unicodedata.normalize("NFC", str(value or "")).strip() or None


def _lens_name(value):
    name = _required(value)
    if SEPARATOR.strip() in name:
        raise ValueError(str(Storage.LENS_NAME_INVALID))
    return name


def _required(value):
    value = _text(value)
    if value is None:
        raise ValueError(str(Storage.VALUE_REQUIRED).format(field="name"))
    return value
