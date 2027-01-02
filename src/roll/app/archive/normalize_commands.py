from __future__ import annotations

from contextlib import closing

import typer

from roll.app.archive.normalize_cli import (
    build_photo_normalization_plans,
    echo_photo_plan_preview,
)
from roll.app.archive.normalization import (
    NormalizationPlan,
    RenameRule,
    apply_normalization_plans,
)
from roll.app.archive.normalization_output import render_normalization_plans
from roll.app.workspace import db, scans
from roll.app.workspace.lock import ArchiveBusy, archive_lock
from roll.helpers.guards import require_config, require_current_archive
from roll.messages import Msg, Normalize, Storage


def normalize(tags: bool, photos: bool) -> None:
    config = require_config()
    archive = require_current_archive(config).resolve()

    if tags:
        # shortcut: transitional stub, remove the flag in the next minor release.
        typer.echo(str(Storage.TAGS_DEPRECATED))
        typer.echo(str(Msg.TAGS_ALREADY_NORMALIZED))
        return

    if photos:
        plans = build_photo_normalization_plans(archive)
        total_rules, has_changes = render_normalization_plans(plans)
        if not has_changes:
            return

        all_conflicts = [conflict for plan in plans for conflict in plan.conflicts]
        if all_conflicts:
            raise typer.Exit(code=1)

        echo_photo_plan_preview(plans)
        if not typer.confirm(
            str(Normalize.QUESTION).format(count=total_rules), default=False
        ):
            return

        try:
            with archive_lock(archive):
                apply_normalization_plans(plans)
        except ArchiveBusy as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)
        return

    with closing(db.connect(archive)) as conn:
        misplaced = scans.misplaced(conn, archive)
        # The final name can get a -N suffix if MM-DD is taken when the move runs.
        rules = [
            RenameRule(
                archive / roll.scans_dir,
                archive / roll.loaded_at[:4] / roll.loaded_at[5:],
            )
            for roll in misplaced
            if roll.scans_dir
        ]
        plan = NormalizationPlan(archive=archive, rules=rules, conflicts=[])
        total_rules, has_changes = render_normalization_plans([plan])
        if not has_changes:
            return

        if not typer.confirm(
            str(Normalize.QUESTION).format(count=total_rules), default=False
        ):
            return

        try:
            scans.normalize(conn, archive, [roll.id for roll in misplaced])
        except (ValueError, ArchiveBusy, OSError) as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)
