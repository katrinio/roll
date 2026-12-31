from contextlib import closing
from pathlib import Path

import typer

from roll.app.archive.selection import select_rolls
from roll.app.workspace import db, rolls
from roll.app.workspace.db import transaction
from roll.helpers.guards import require_ready
from roll.helpers.output import echo_list
from roll.messages import Msg


def process_archives(archives: list[Path]) -> int:
    return batch_rolls(archives, statuses=["loaded"], status="processing")


def batch_rolls(
    archives: list[Path],
    *,
    year: str | None = None,
    films: list[str] | None = None,
    cameras: list[str] | None = None,
    statuses: list[str] | None = None,
    lenses: list[str] | None = None,
    status: str | None = None,
    set_camera: str | None = None,
    add_features: list[str] | None = None,
    add_tags: list[str] | None = None,
) -> int:
    archives = [require_ready(archive) for archive in archives]
    selected = select_rolls(
        archives,
        year=year,
        films=films,
        cameras=cameras,
        statuses=statuses,
        lenses=lenses,
    )

    if not selected:
        typer.echo(str(Msg.NO_RESULTS))
        return 0

    preview = [
        str(archive / roll.scans_dir if roll.scans_dir else rolls.label(roll))
        for archive, roll in selected
    ]
    typer.echo(f"{Msg.BATCH_WILL_PROCESS} {len(preview)}")
    echo_list(preview)

    if not typer.confirm(Msg.BATCH_CONFIRM, default=False):
        return 0

    changed = 0
    for archive in archives:
        chosen = [roll for owner, roll in selected if owner == archive]
        try:
            # The rolls of one archive change together or not at all.
            with closing(db.connect(archive)) as conn, transaction(conn):
                for roll in chosen:
                    if status is not None and status != roll.status:
                        rolls.set_status(conn, roll.id, status)
                    if set_camera is not None:
                        rolls.update(conn, roll.id, camera=set_camera)
                    if add_features:
                        rolls.add_terms(conn, roll.id, "features", add_features)
                    if add_tags:
                        rolls.add_terms(conn, roll.id, "keywords", add_tags)
        except ValueError as exc:
            typer.echo(f"{archive}: {exc}")
            raise typer.Exit(code=1)
        changed += len(chosen)

    typer.echo(f"{Msg.BATCH_PROCESSED} {changed}")
    return changed
