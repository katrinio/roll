from __future__ import annotations

from roll.app.archive.search import search_rolls_by_filters
from roll.app.archive.search_output import render_search_results
from roll.app.archive.stats_output import render_stats_report
from roll.app.archive.status_output import render_status_report
from roll.app.diagnostics.doctor_output import render_doctor
from collections import Counter
from contextlib import closing

from roll.app.workspace import db, dictionaries, equipment, stock
from roll.app.archive.selection import split_csv, split_statuses
from roll.filesystem import (
    build_archive_tree,
    count_photo_files,
    find_roll_folders,
)
from roll.helpers.output import echo_lines, echo_section
from roll.messages import Msg
from roll.helpers.guards import require_archive, require_config
import typer


def scan() -> None:
    archive = require_archive(require_config())

    if not archive.exists():
        typer.echo(f"{Msg.ARCHIVE_MISSING} {archive}")
        raise typer.Exit(code=1)

    from roll.app.archive.search import find_rolls

    echo_section(Msg.ARCHIVE_HEADER, [str(archive)])
    roll_folders = find_roll_folders(archive)
    tree = build_archive_tree(archive)
    linked = {roll.scans_dir for roll in find_rolls(archive) if roll.scans_dir}
    photo_count = sum(count_photo_files(archive / folder) for folder in linked)

    if tree:
        typer.echo(str(Msg.TREE_HEADER))
        echo_lines(tree)
        typer.echo("")

    typer.echo(f"{Msg.FOLDERS} {len(roll_folders)}")
    typer.echo(f"{Msg.FILES} {photo_count}")


def status() -> None:
    archive = require_archive(require_config())

    from roll.app.archive.search import find_rolls
    from roll.app.archive.stats import _count_statuses

    roll_folders = find_roll_folders(archive)
    rolls = find_rolls(archive)
    linked = {archive / roll.scans_dir for roll in rolls if roll.scans_dir}
    unlinked = [folder for folder in roll_folders if folder not in linked]
    without_folder = sum(1 for roll in rolls if not roll.scans_dir)

    # Film in the fridge counts by the piece; failed there is failed too.
    counts = Counter({"available": 0, **_count_statuses(rolls)})
    with closing(db.connect(archive)) as conn:
        for item in stock.items(conn):
            counts["failed" if item.failed else "available"] += item.quantity

    render_status_report(archive, roll_folders, unlinked, counts, without_folder)


def stats(year: str | None, verbose: bool) -> None:
    archive = require_archive(require_config())
    render_stats_report(archive, year, verbose)


def vocab() -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        for title, items in (
            (Msg.VOCAB_FILMS, dictionaries.values(conn, "films")),
            (Msg.VOCAB_CAMERAS, dictionaries.values(conn, "cameras")),
            (Msg.VOCAB_LENSES, [lens["label"] for lens in equipment.lenses(conn)]),
            (Msg.VOCAB_ADAPTERS, [a["name"] for a in equipment.adapters(conn)]),
            (Msg.VOCAB_MOUNTS, dictionaries.values(conn, "mounts")),
            (Msg.VOCAB_FEATURES, dictionaries.values(conn, "features")),
            (Msg.VOCAB_KEYWORDS, dictionaries.values(conn, "keywords")),
        ):
            echo_section(title, [f"- {item}" for item in items])


def search(
    year: str | None = None,
    film: str | None = None,
    camera: str | None = None,
    status: str | None = None,
    query: str | None = None,
    lens: str | None = None,
) -> None:
    if not any([year, film, camera, status, query, lens]):
        typer.echo(str(Msg.SEARCH_NEEDS_QUERY_OR_FILTERS))
        raise typer.Exit(code=1)

    archive = require_archive(require_config())
    results = search_rolls_by_filters(
        [archive],
        year=year,
        films=split_csv(film),
        cameras=split_csv(camera),
        statuses=split_statuses(status),
        lenses=split_csv(lens),
        query=query,
    )

    if not results:
        typer.echo(str(Msg.NO_RESULTS))
        return

    render_search_results(results)


def doctor(fix: bool, verbose: bool) -> None:
    if render_doctor(fix=fix, verbose=verbose):
        raise typer.Exit(code=1)
