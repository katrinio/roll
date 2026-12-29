"""Web views of rolls and their edits, through the same services as the CLI."""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from roll.app.archive import sheets
from roll.app.workspace import dictionaries, films, rolls, scans
from roll.app.workspace.db import transaction
from roll.filesystem import SHEET_NAME

TITLE = {"loaded_at", "film", "camera"}  # what the contact sheet shows


def sheet_path(root: Path, roll: rolls.Roll) -> Path | None:
    """The roll's contact sheet, if it is a regular file in a regular folder."""
    if not roll.scans_dir:
        return None
    folder = root / roll.scans_dir
    image = folder / SHEET_NAME
    if folder.is_symlink() or folder.parent.is_symlink() or image.is_symlink():
        return None
    return image if image.is_file() else None


def has_scans(root: Path, roll: rolls.Roll) -> bool:
    folder = root / roll.scans_dir if roll.scans_dir else None
    if folder is None or folder.is_symlink() or not folder.is_dir():
        return False
    try:
        return bool(sheets.sources(folder))
    except OSError:
        return False


def describe(root: Path, roll: rolls.Roll, stored_sheet: bool | None = None):
    """stored_sheet comes from rl serve, which never looks into roll folders."""
    folder_name = PurePosixPath(roll.scans_dir).name if roll.scans_dir else None
    return dict(
        id=roll.id,
        name=roll.name or folder_name or rolls.label(roll),
        custom_name=roll.name or "",
        comment=roll.comment or "",
        status=roll.status,
        film=roll.film,
        camera=roll.camera,
        loaded_at=roll.loaded_at,
        features=roll.features,
        keywords=roll.keywords,
        lenses=roll.lenses,
        original_source=roll.original_source,
        digital_copy=roll.digital_copy,
        original_status=roll.original_status,
        sheet=sheet_path(root, roll) is not None
        if stored_sheet is None
        else stored_sheet,
        scans=has_scans(root, roll) if stored_sheet is None else False,
    )


def refresh_sheet(root: Path, roll: rolls.Roll) -> bool:
    """Build or retitle a processed roll's sheet now, as the CLI startup check would.

    False if it failed: the change that led here is already saved."""
    if roll.status != "processed" or not roll.scans_dir:
        return False
    folder, cfg = root / roll.scans_dir, sheets.Settings()
    try:
        state = sheets.inspect(folder, cfg)
        if state and sheets.needs_update(folder, state, force=False):
            sheets.rebuild(folder, state, cfg, lambda *_: None)
    except (OSError, ValueError, sheets.SnapshotChanged):
        return False
    return sheet_path(root, roll) is not None


def edit_tags(conn, roll_id: str, tag: str, remove: bool) -> rolls.Roll:
    if not tag.strip():
        raise ValueError("Enter a tag.")
    if remove:
        return rolls.remove_terms(conn, roll_id, "keywords", [tag])
    tokens = [token for token in tag.split(",") if token.strip()]
    return rolls.add_terms(conn, roll_id, "keywords", tokens)


def edit_roll(
    conn, root: Path, roll_id: str, changes: dict, refresh: bool = True
) -> rolls.Roll:
    """Save the changed fields, tags and features of one roll in one transaction.

    For tags and features the page sends the list its form showed as <kind>_seen, and only
    the difference is applied: values added to it are added, values removed from it are
    dropped. A value added meanwhile elsewhere stays, and one removed meanwhile stays gone."""
    changes = dict(changes)
    seen = {kind: changes.pop(f"{kind}_seen", []) for kind in ("keywords", "features")}
    terms = {kind: changes.pop(kind) for kind in seen if kind in changes}
    lenses = changes.pop("lenses", None)
    with transaction(conn):
        if changes:
            rolls.update(conn, roll_id, **changes)
        if lenses is not None:
            rolls.set_lenses(conn, roll_id, lenses)
        for kind, values in terms.items():
            kept = {dictionaries.key(v) for v in values if v.strip()}
            shown = {dictionaries.key(v) for v in seen[kind]}
            dropped = [v for v in seen[kind] if dictionaries.key(v) not in kept]
            added = [
                v for v in values if v.strip() and dictionaries.key(v) not in shown
            ]
            rolls.remove_terms(conn, roll_id, kind, dropped)
            rolls.add_terms(conn, roll_id, kind, added)
        roll = rolls.get(conn, roll_id)
    if refresh and TITLE & changes.keys():
        refresh_sheet(root, roll)
    return roll


@dataclass
class ImportPlan:
    folder: Path
    files: list
    in_place: bool


def plan_import(conn, root: Path, path: str) -> ImportPlan:
    folder, files = scans.check_new(conn, root, Path(path.strip()))
    in_place = folder.is_relative_to(root)
    if in_place and (
        (folder / SHEET_NAME).is_symlink() or (folder / SHEET_NAME).exists()
    ):
        raise ValueError("Choose a flat scan folder without an existing sheet.")
    return ImportPlan(folder, files, in_place)


def import_roll(conn, root: Path, plan: ImportPlan, fields: dict, tags: list[str]):
    values = {
        name: fields[name].strip() for name in ("name", "loaded_at", "camera", "film")
    }
    if not all(values.values()):
        raise ValueError("Name, date, camera and film are required.")
    values["film"] = films.pick(
        conn, values["film"], fields.get("film_iso"), fields.get("film_format")
    )
    roll_id = scans.import_new(
        conn,
        root,
        plan.folder,
        status="processed",
        keywords=[tag for tag in tags if tag.strip()],
        lenses=fields.get("lenses", []),
        **values,
    )
    return rolls.get(conn, roll_id)
