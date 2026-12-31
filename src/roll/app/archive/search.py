import re
from contextlib import closing
from pathlib import Path

from roll.app.archive.selection import normalize_text, select_rolls
from roll.app.workspace import db, rolls


def find_rolls(archive: Path) -> list[rolls.Roll]:
    with closing(db.connect(archive)) as conn:
        return rolls.list_all(conn)


def search_rolls_by_filters(
    archives: list[Path],
    *,
    year: str | None = None,
    films: list[str] | None = None,
    cameras: list[str] | None = None,
    statuses: list[str] | None = None,
    lenses: list[str] | None = None,
    query: str | None = None,
) -> list[tuple[Path, rolls.Roll]]:
    found = select_rolls(
        archives,
        year=year,
        films=films,
        cameras=cameras,
        statuses=statuses,
        lenses=lenses,
    )
    if not query:
        return found
    words = _searchable(query).split()
    return [
        item
        for item in found
        if all(word in _searchable_text(item[1]) for word in words)
    ]


def _searchable(text: str) -> str:
    # Any dash finds a hyphen: the web shows a lens stored as 35-70mm as 35–70 mm.
    return re.sub(r"[\u2010-\u2015\u2212]", "-", normalize_text(text))


def _searchable_text(roll: rolls.Roll) -> str:
    return _searchable(
        " ".join(
            [
                roll.name or "",
                roll.comment or "",
                roll.film,
                roll.camera,
                *roll.lenses,
                roll.loaded_at,
                *roll.features,
                *roll.keywords,
            ]
        )
    )
