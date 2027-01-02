"""Web views of rolls and their edits, through the same services as the CLI."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from roll.app.workspace import dictionaries, films, rolls, scans, sheets
from roll.app.workspace.db import transaction
from roll.app.workspace.statuses import WITH_SHEET, allowed
from roll.filesystem import SHEET_NAME, contact_sheet

TITLE = {"loaded_at", "film", "camera"}  # what the contact sheet shows


def sheet_path(root: Path, roll: rolls.Roll) -> Path | None:
    return contact_sheet(root, roll.scans_dir)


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
    sheet = sheet_path(root, roll) is not None if stored_sheet is None else stored_sheet
    return dict(
        revision=sha256(repr((roll, sheet)).encode()).hexdigest(),
        id=roll.id,
        name=roll.name or roll.loaded_at,
        custom_name=roll.name or "",
        comment=roll.comment or "",
        status=roll.status,
        next=allowed(roll.status, roll.failed_from),
        failed_from=roll.failed_from,
        failed_comment=roll.failed_comment or "",
        film=roll.film,
        camera=roll.camera,
        loaded_at=roll.loaded_at,
        exposure_index=roll.exposure_index,
        features=roll.features,
        keywords=roll.keywords,
        lenses=roll.lenses,
        original_source=roll.original_source,
        digital_copy=roll.digital_copy,
        original_status=roll.original_status,
        sheet=sheet,
        scans=has_scans(root, roll) if stored_sheet is None else False,
    )


def refresh_sheet(root: Path, roll: rolls.Roll, added: bool = False) -> None:
    """Build or retitle a roll's sheet now, as the CLI startup check would.

    added: the user has just added scans or asked for the sheet, so a loaded roll gets one
    too. A sheet that cannot be built is left out: the change that led here is saved."""
    wanted = roll.status in WITH_SHEET or (added and roll.status != "failed")
    if not wanted or not roll.scans_dir:
        return
    folder, cfg = root / roll.scans_dir, sheets.Settings()
    try:
        state = sheets.inspect(folder, cfg)
        if state and sheets.needs_update(folder, state, force=False):
            sheets.rebuild(folder, state, cfg, lambda *_: None)
    except OSError, ValueError, sheets.SnapshotChanged:
        pass


def add_sheet(conn, root: Path, roll: rolls.Roll) -> dict:
    """Build the sheet the user asked for. Only a complete one archives the roll."""
    if roll.status == "failed":
        return describe(root, roll)
    refresh_sheet(root, roll, added=True)
    folder = root / roll.scans_dir if roll.scans_dir else None
    if done := sheets.finish(conn, roll.id, folder):
        return describe(root, done)
    return describe(root, roll) | {
        "notice": "The scans are saved, but there is no complete contact sheet of them, "
        "so the status stays as it is. Check the scans."
    }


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
    if not all(value for name, value in values.items() if name != "name"):
        raise ValueError("Date, camera and film are required.")
    values["film"] = films.pick(
        conn, values["film"], fields.get("film_iso"), fields.get("film_format")
    )
    roll_id = scans.import_new(
        conn,
        root,
        plan.folder,
        status="archived",
        keywords=[tag for tag in tags if tag.strip()],
        lenses=fields.get("lenses", []),
        exposure_index=fields.get("exposure_index"),
        **values,
    )
    return rolls.get(conn, roll_id)
