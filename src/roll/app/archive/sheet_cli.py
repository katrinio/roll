import sqlite3
from pathlib import Path

import typer

from roll.app.archive.sheet_watch import sync_sheets
from roll.app.archive.sheets import roll_for
from roll.app.workspace.config import load_config
from roll.app.workspace.statuses import WITH_SHEET
from roll.helpers.guards import require_config
from roll.messages import Msg


def report(path, error):
    message = Msg.SHEET_CONFLICT if isinstance(error, FileExistsError) else error
    typer.echo(f"{Msg.SHEET_ERROR} {path} — {message}", err=True)


def startup():
    try:
        archives = load_config().archives
    except (OSError, ValueError):
        return
    for _ in sync_sheets(archives, warn=report, startup=True):
        pass


def sheet(
    roll: Path | None = typer.Argument(None, help=str(Msg.SHEET_ROLL)),
    force: bool = typer.Option(False, "--force", help=str(Msg.SHEET_FORCE)),
    watch: bool = typer.Option(False, "--watch", help=str(Msg.SHEET_WATCH)),
):
    archives = [path.resolve() for path in require_config().archives]
    selected = None
    if roll is not None:
        selected = roll.expanduser().resolve()
        year = selected.parent
        try:
            index = roll_for(selected) if year.parent in archives else None
        except (OSError, ValueError, sqlite3.Error) as error:
            raise typer.BadParameter(str(error)) from error
        if (
            not index
            or index.status not in WITH_SHEET
            or not year.name.isdigit()
            or len(year.name) != 4
            or selected.name.startswith(".")
        ):
            raise typer.BadParameter(str(Msg.SHEET_ROLL))
        archives = [year.parent]

    failed = False

    def warn(path, error):
        nonlocal failed
        failed = True
        report(path, error)

    if watch:
        typer.echo(Msg.SHEET_WATCH)
    try:
        for folder in sync_sheets(
            archives, selected=selected, force=force, watch=watch, warn=warn
        ):
            typer.echo(f"{Msg.SHEET_UPDATED} {folder}")
    except KeyboardInterrupt:
        return
    if failed:
        raise typer.Exit(1)
