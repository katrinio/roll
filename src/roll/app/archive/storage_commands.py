from pathlib import Path

import typer

import sqlite3
from contextlib import closing

from roll.app.archive import sheets
from roll.app.archive.sheet_cli import report
from roll.app.archive.sheet_watch import sync_sheets
from roll.app.workspace import archive_db, db, rolls, scans as folders
from roll.app.workspace.lock import ArchiveBusy
from roll.app.workspace.statuses import STAGES, WITH_SHEET
from roll.helpers.guards import require_archive, require_config, select_archive
from roll.helpers.output import echo_section
from roll.messages import Msg, Storage


def migrate(dry_run: bool) -> None:
    # No entry check here: migrate is what turns a legacy archive into a ready one.
    archive = select_archive(require_config()).resolve()
    try:
        report = archive_db.migrate(archive, dry_run=dry_run)
    except (ValueError, ArchiveBusy) as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)
    if report.status == "already":
        typer.echo(str(Storage.ALREADY_MIGRATED))
        return

    counts = report.counts
    values = sum(counts[kind] for kind in ("films", "cameras", "features", "keywords"))
    typer.echo(
        str(Storage.SUMMARY).format(
            rolls=counts["rolls"], stock=counts["stock"], values=values
        )
    )
    if report.notices:
        echo_section(Storage.NOTICES, [f"- {line}" for line in report.notices])
    if report.errors:
        echo_section(Storage.ERRORS, [f"- {line}" for line in report.errors])
        typer.echo(str(Storage.MIGRATION_BLOCKED))
        raise typer.Exit(code=1)
    if report.status == "dry_run":
        typer.echo(str(Storage.DRY_RUN))
    else:
        typer.echo(str(Storage.MIGRATED).format(path=archive / ".roll" / "roll.db"))


def export(target: Path | None) -> None:
    archive = require_archive(require_config())
    try:
        path = archive_db.export_archive(
            archive, target.expanduser().resolve() if target else None
        )
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)
    typer.echo(str(Storage.EXPORTED).format(path=path))


def import_export(folder: Path) -> None:
    archive = require_archive(require_config())
    try:
        count = archive_db.import_archive(archive, folder.expanduser().resolve())
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)
    typer.echo(str(Storage.IMPORTED).format(rolls=count))


def backup() -> None:
    archive = require_archive(require_config())
    typer.echo(str(Storage.BACKED_UP).format(path=archive_db.backup(archive)))


def publish(target: Path) -> None:
    from roll.app.archive.server_catalog import publish as publish_catalog

    archive = require_archive(require_config()).resolve()
    target = target.expanduser().absolute()
    try:
        rolls_count, sheets, positions = publish_catalog(archive, target)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)
    typer.echo(
        str(Storage.PUBLISHED).format(
            rolls=rolls_count, sheets=sheets, stock=positions, path=target
        )
    )


def scans(path: Path | None) -> None:
    from roll.app.flows.stock_edit import _choose_roll

    archive = require_archive(require_config()).resolve()
    with closing(db.connect(archive)) as conn:
        all_rolls = rolls.list_all(conn)
        if not all_rolls:
            typer.echo(str(Msg.NO_ROLLS))
            raise typer.Exit(code=1)
        roll = _choose_roll(all_rolls)
        try:
            if path is None:
                folder = folders.ensure_folder(conn, archive, roll.id)
            else:
                folder = folders.attach(
                    conn, archive, roll.id, path.expanduser().absolute()
                )
        except (ValueError, LookupError, ArchiveBusy, OSError, sqlite3.Error) as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)
    typer.echo(str(Storage.SCANS_FOLDER).format(path=folder))
    # Scans added on purpose: a loaded roll gets its sheet too, and a complete one archives it.
    statuses = STAGES if path else WITH_SHEET
    for _ in sync_sheets([archive], selected=folder, warn=report, statuses=statuses):
        pass
    if path is None or roll.status == "failed":
        return
    try:
        complete = sheets.is_current(folder, sheets.Settings())
    except OSError:
        complete = False  # already reported
    with closing(db.connect(archive)) as conn:
        if complete:
            roll = rolls.finish(conn, roll.id)[0]
    message = Msg.SCANS_ARCHIVED if complete else Msg.SCANS_NO_SHEET
    typer.echo(str(message).format(status=roll.status))
