from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from roll.app.workspace.statuses import VALID_STATUSES
from roll.messages import Storage


def split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def split_statuses(value: str | None) -> list[str]:
    """Statuses from the command line. An unknown one, such as processed of earlier
    versions, is refused: it would silently find nothing."""
    statuses = [normalize_text(status) for status in split_csv(value)]
    for status in statuses:
        if status not in VALID_STATUSES:
            raise typer.BadParameter(
                str(Storage.STATUS_INVALID).format(
                    status=status, valid=", ".join(VALID_STATUSES)
                )
            )
    return statuses


def normalize_set(values: list[str] | None) -> set[str]:
    return {normalize_text(value) for value in values or [] if value}


def normalize_text(value: str) -> str:
    return value.casefold().strip()


def matches_year(loaded_at: str, year: str | None) -> bool:
    return year is None or loaded_at[:4] == year


def matches_any(value: str, candidates: set[str]) -> bool:
    return not candidates or normalize_text(value) in candidates


def select_rolls(
    archives: list[Path],
    *,
    year: str | None = None,
    films: list[str] | None = None,
    cameras: list[str] | None = None,
    statuses: list[str] | None = None,
    lenses: list[str] | None = None,
) -> list[tuple[Path, Any]]:
    """Matching rolls of every archive, each with its archive."""
    from roll.app.archive.search import find_rolls
    from roll.app.workspace.equipment import lens_key
    from roll.app.workspace.films import fold

    selected: list[tuple[Path, Any]] = []
    film_set = {fold(value) for value in films or [] if value}
    camera_set = normalize_set(cameras)
    status_set = normalize_set(statuses)
    lens_set = {lens_key(value) for value in lenses or []}

    for archive in archives:
        for roll in find_rolls(archive):
            if not matches_year(roll.loaded_at, year):
                continue
            # A film is found by its full label or by its name alone.
            name = roll.film.split(" · ", 1)[0]
            if film_set and not film_set & {fold(roll.film), fold(name)}:
                continue
            if not matches_any(roll.camera, camera_set):
                continue
            if not matches_any(roll.status, status_set):
                continue
            # A lens is found by its full label or by its name alone.
            if lens_set and not lens_set & {
                lens_key(text)
                for label in roll.lenses
                for text in (label, label.split(" · ", 1)[0])
            }:
                continue
            selected.append((archive, roll))

    return selected
