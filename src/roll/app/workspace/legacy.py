"""TOML archives: the legacy layout and exports share one format and one parser."""

import sqlite3
import tomllib
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath

import tomlkit
from tomlkit.exceptions import TOMLKitError

from roll.app.workspace import dictionaries, rolls, stock
from roll.app.workspace.statuses import VALID_STATUSES
from roll.filesystem import find_roll_folders
from roll.messages import Storage
from roll.version import get_version

FORMAT = 1
KINDS = ("films", "cameras", "features", "keywords")
TEXT = ("name", "comment", "original_source", "digital_copy", "original_status")
LEGACY_FIELDS = {"status", "film", "camera", "loaded_at", "keywords", "features", *TEXT}
EXPORT_FIELDS = LEGACY_FIELDS | {"id", "scans_dir", "created_at", "updated_at"}


@dataclass
class Record:
    where: str
    fields: dict  # TOML names; "id" only in exports


@dataclass
class Source:
    rolls: list[Record] = field(default_factory=list)
    stock: list[tuple[str, int, str | None]] = field(default_factory=list)
    vocabulary: dict[str, list[str]] = field(
        default_factory=lambda: {k: [] for k in KINDS}
    )
    errors: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {"rolls": len(self.rolls), "stock": len(self.stock)} | {
            kind: len(values) for kind, values in self.vocabulary.items()
        }


def read_legacy(archive: Path) -> Source:
    source = Source()
    workspace = archive / ".roll"
    _read_vocabulary(workspace / "vocabulary", source)
    _read_stock(workspace / "stock.toml", source)
    for folder in find_roll_folders(archive):
        index = folder / "roll.toml"
        if not (index.exists() or index.is_symlink()):
            continue
        where = index.relative_to(archive).as_posix()
        if (
            any(p.is_symlink() for p in (folder.parent, folder, index))
            or not index.is_file()
        ):
            source.errors.append(str(Storage.NOT_REGULAR).format(where=where))
            continue
        text = _read_text(index, where, source)
        if text is not None:
            _read_roll(
                text,
                where,
                source,
                LEGACY_FIELDS,
                folder.relative_to(archive).as_posix(),
            )
    _report_merges(source)
    return source


def read_export(path: Path) -> Source:
    source = Source()
    manifest = _load(path / "manifest.toml", "manifest.toml", source)
    if manifest is None:
        return source
    if manifest.get("format") != FORMAT:
        source.errors.append(
            str(Storage.FORMAT_UNSUPPORTED).format(format=manifest.get("format"))
        )
        return source
    _read_vocabulary(path / "vocabulary", source)
    _read_stock(path / "stock.toml", source)
    for index in sorted((path / "rolls").glob("*.toml")):
        where = f"rolls/{index.name}"
        text = _read_text(index, where, source)
        if text is not None:
            _read_roll(text, where, source, EXPORT_FIELDS)
    expected = manifest.get("counts", {})
    for what, found in source.counts().items():
        if expected.get(what) != found:
            source.errors.append(
                str(Storage.COUNT_MISMATCH).format(
                    what=what, expected=expected.get(what), found=found
                )
            )
    return source


def write(conn: sqlite3.Connection, source: Source) -> None:
    """Insert everything. Vocabulary goes first, so its spellings win."""
    for kind, values in source.vocabulary.items():
        for value in values:
            dictionaries.ensure(conn, kind, value)
    for film, quantity, comment in source.stock:
        stock.add(conn, film, quantity, comment)
    for record in source.rolls:
        values = dict(record.fields)
        rolls.create(conn, roll_id=values.pop("id", None), **values)


def verify(conn: sqlite3.Connection, source: Source) -> list[str]:
    problems = []
    stored = rolls.list_all(conn)
    if len(stored) != len(source.rolls):
        problems.append(
            str(Storage.COUNT_MISMATCH).format(
                what="rolls", expected=len(source.rolls), found=len(stored)
            )
        )
    by_id = {roll.id: roll for roll in stored}
    by_folder = {roll.scans_dir: roll for roll in stored if roll.scans_dir}
    for record in source.rolls:
        values = record.fields
        roll = (
            by_id.get(values["id"])
            if "id" in values
            else by_folder.get(values["scans_dir"])
        )
        if roll is None or _comparable(values) != _comparable(roll_fields(roll)):
            problems.append(str(Storage.DATA_DIFFERS).format(where=record.where))

    expected = Counter()
    for film, quantity, comment in source.stock:
        expected[dictionaries.key(film), (comment or "").strip() or None] += quantity
    found = Counter()
    for item in stock.items(conn):
        found[dictionaries.key(item.film), item.comment] += item.quantity
    if expected != found:
        problems.append(str(Storage.DATA_DIFFERS).format(where="stock"))

    for kind, values in source.vocabulary.items():
        keys = {dictionaries.key(value) for value in dictionaries.values(conn, kind)}
        if not {dictionaries.key(dictionaries.clean(kind, v)) for v in values} <= keys:
            problems.append(
                str(Storage.DATA_DIFFERS).format(where=f"vocabulary/{kind}")
            )

    if conn.execute("PRAGMA foreign_key_check").fetchall():
        problems.append(str(Storage.DATA_DIFFERS).format(where="foreign keys"))
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        problems.append(str(Storage.DATA_DIFFERS).format(where="integrity"))
    return problems


def export(conn: sqlite3.Connection, target: Path) -> None:
    """Write the whole database as TOML into a new folder."""
    # One read snapshot: a roll loaded from stock meanwhile must be in both lists or in neither.
    conn.execute("BEGIN")
    try:
        all_rolls = rolls.list_all(conn)
        items = stock.items(conn)
        vocabulary = {kind: dictionaries.values(conn, kind) for kind in KINDS}
    finally:
        conn.execute("COMMIT")

    (target / "rolls").mkdir(parents=True)
    (target / "vocabulary").mkdir()
    for roll in all_rolls:
        doc = tomlkit.document()
        for name, value in roll_fields(roll).items():
            if value is not None and name != "extra":
                doc[name] = value
        for name, value in tomlkit.parse(roll.extra).items():
            doc[name] = value
        _write(target / "rolls" / f"{roll.id}.toml", tomlkit.dumps(doc))

    entries = tomlkit.aot()
    for item in items:
        entry = tomlkit.table()
        entry["film"] = item.film
        entry["quantity"] = item.quantity
        if item.comment is not None:
            entry["comment"] = item.comment
        entries.append(entry)
    _write(target / "stock.toml", tomlkit.dumps({"items": entries}) if items else "")

    counts = {"rolls": len(all_rolls), "stock": len(items)}
    for kind, values in vocabulary.items():
        counts[kind] = len(values)
        _write(target / "vocabulary" / f"{kind}.txt", "".join(f"{v}\n" for v in values))

    manifest = {
        "format": FORMAT,
        "version": get_version(),
        "exported_at": datetime.now().astimezone().replace(microsecond=0),
        "counts": counts,
    }
    _write(target / "manifest.toml", tomlkit.dumps(manifest))


def roll_fields(roll: rolls.Roll) -> dict:
    """A roll under its TOML names, in export order."""
    return {
        "id": roll.id,
        "name": roll.name,
        "status": roll.status,
        "film": roll.film,
        "camera": roll.camera,
        "loaded_at": roll.loaded_at,
        "comment": roll.comment,
        "scans_dir": roll.scans_dir,
        "original_source": roll.original_source,
        "digital_copy": roll.digital_copy,
        "original_status": roll.original_status,
        "keywords": roll.keywords,
        "features": roll.features,
        "created_at": roll.created_at,
        "updated_at": roll.updated_at,
        "extra": roll.extra,
    }


def _comparable(values: dict) -> dict:
    # Both sides of a transfer reduced to what must survive it.
    def keys(kind):
        return sorted(
            {
                dictionaries.key(dictionaries.clean(kind, v))
                for v in values.get(kind, [])
            }
        )

    return {
        "status": values["status"],
        "film": dictionaries.key(values["film"]),
        "camera": dictionaries.key(values["camera"]),
        "loaded_at": values["loaded_at"],
        "keywords": keys("keywords"),
        "features": keys("features"),
        "name": values.get("name"),
        "comment": values.get("comment"),
        **{name: values.get(name, "unknown") for name in TEXT[2:]},
        "scans_dir": values.get("scans_dir"),
        "extra": tomllib.loads(values.get("extra", "")),
    }


def _read_roll(text, where, source, allowed, scans_dir=None):
    try:
        plain, doc = tomllib.loads(text), tomlkit.parse(text)
    except (tomllib.TOMLDecodeError, TOMLKitError) as exc:
        source.errors.append(
            str(Storage.FILE_UNREADABLE).format(where=where, error=exc)
        )
        return
    errors = []

    def invalid(name, missing=False):
        message = Storage.FIELD_MISSING if missing else Storage.FIELD_INVALID
        errors.append(str(message).format(where=where, field=name))

    def text_value(name, required=False):
        value = plain.get(name)
        if value is None or value == "":
            if required:
                invalid(name, missing=True)
            return None
        if isinstance(value, (list, dict)):
            invalid(name)
            return None
        if not isinstance(value, str):
            source.notices.append(
                str(Storage.FIELD_CONVERTED).format(where=where, field=name)
            )
            value = str(value)
        return value.strip() or None

    values = {"film": text_value("film", True), "camera": text_value("camera", True)}
    status = plain.get("status")
    if status not in VALID_STATUSES:
        invalid("status", missing=status is None)
    values["status"] = status
    loaded_at = _parse_date(plain.get("loaded_at"))
    if loaded_at is None:
        invalid("loaded_at", missing="loaded_at" not in plain)
    elif isinstance(plain["loaded_at"], str) and plain["loaded_at"] != loaded_at:
        source.notices.append(
            str(Storage.DATE_NORMALIZED).format(
                where=where, old=plain["loaded_at"], new=loaded_at
            )
        )
    values["loaded_at"] = loaded_at
    for name in ("keywords", "features"):
        items = plain.get(name, [])
        if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
            invalid(name)
        values[name] = (
            [v for v in items if isinstance(v, str) and v.strip()]
            if isinstance(items, list)
            else []
        )
    for name in TEXT:
        value = text_value(name)
        if value is not None:
            values[name] = value

    if allowed is EXPORT_FIELDS:
        try:
            values["id"] = str(uuid.UUID(str(plain.get("id"))))
        except ValueError:
            invalid("id", missing="id" not in plain)
        scans_dir = plain.get("scans_dir")
        if scans_dir is not None and not _safe_relative(scans_dir):
            invalid("scans_dir")
        for name in ("created_at", "updated_at"):
            if name in plain:
                values[name] = str(plain[name])
    if scans_dir is not None:
        values["scans_dir"] = scans_dir

    unknown = [name for name in plain if name not in allowed]
    for name in unknown:
        if name in rolls.KNOWN_FIELDS:  # e.g. an "id" key in a legacy roll.toml
            invalid(name)
    extra = tomlkit.document()
    for name in unknown:
        extra[name] = doc[name]
    values["extra"] = tomlkit.dumps(extra) if unknown else ""
    if tomllib.loads(values["extra"]) != {name: plain[name] for name in unknown}:
        invalid(", ".join(unknown))
    if errors:
        source.errors.extend(errors)
    else:
        source.rolls.append(Record(where, values))


def _read_stock(path, source):
    plain = _load(path, path.name, source) if path.exists() else None
    if plain is None:
        return
    items = plain.get("items", [])
    if not isinstance(items, list):
        source.errors.append(
            str(Storage.FIELD_INVALID).format(where=path.name, field="items")
        )
        return
    for number, item in enumerate(items, 1):
        where = f"{path.name} #{number}"
        film = item.get("film") if isinstance(item, dict) else None
        quantity = item.get("quantity") if isinstance(item, dict) else None
        comment = item.get("comment") if isinstance(item, dict) else None
        if not isinstance(film, str) or not film.strip():
            source.errors.append(
                str(Storage.FIELD_INVALID).format(where=where, field="film")
            )
        elif (
            isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0
        ):
            source.errors.append(
                str(Storage.FIELD_INVALID).format(where=where, field="quantity")
            )
        elif comment is not None and not isinstance(comment, str):
            source.errors.append(
                str(Storage.FIELD_INVALID).format(where=where, field="comment")
            )
        else:
            source.stock.append(
                (film.strip(), quantity, (comment or "").strip() or None)
            )


def _read_vocabulary(folder, source):
    for kind in KINDS:
        path = folder / f"{kind}.txt"
        text = (
            _read_text(path, f"vocabulary/{kind}.txt", source) if path.is_file() else ""
        )
        source.vocabulary[kind] = [
            line.strip() for line in (text or "").splitlines() if line.strip()
        ]


def _report_merges(source):
    # Values that differ only in case or spacing become one; say which spelling stays.
    kept = {}

    def see(kind, value):
        name = dictionaries.clean(kind, value)
        first = kept.setdefault((kind, dictionaries.key(name)), name)
        if first != name:
            source.notices.append(
                str(Storage.VALUE_MERGED).format(kind=kind, value=name, kept=first)
            )

    for kind, values in source.vocabulary.items():
        for value in values:
            see(kind, value)
    for film, _, _ in source.stock:
        see("films", film)
    for record in source.rolls:
        see("films", record.fields["film"])
        see("cameras", record.fields["camera"])
        for kind in ("keywords", "features"):
            for value in record.fields[kind]:
                see(kind, value)
    source.notices = list(dict.fromkeys(source.notices))


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    # Older archives also wrote YYYY.MM.DD, YYYY/MM/DD and dates with a time part.
    text = value.strip().split("T")[0].split(" ")[0].replace(".", "-").replace("/", "-")
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.isoformat() == text else None


def _safe_relative(value):
    # Paths in an export are input from a file: keep them inside the archive.
    if not isinstance(value, str) or not value:
        return False
    path = PurePosixPath(value)
    return (
        not path.is_absolute() and ".." not in path.parts and path.parts[0] != ".roll"
    )


def _load(path, where, source):
    text = _read_text(path, where, source)
    if text is None:
        return None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        source.errors.append(
            str(Storage.FILE_UNREADABLE).format(where=where, error=exc)
        )
        return None


def _read_text(path, where, source):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        source.errors.append(
            str(Storage.FILE_UNREADABLE).format(where=where, error=exc)
        )
        return None


def _write(path, text):
    path.write_text(text, encoding="utf-8")
