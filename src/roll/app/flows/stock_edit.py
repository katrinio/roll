from __future__ import annotations

from contextlib import closing
import textwrap

import typer
from prompt_toolkit import prompt
from prompt_toolkit.completion import FuzzyCompleter, WordCompleter

from roll.app.archive.batch import batch_rolls
from roll.app.archive.selection import split_csv, split_statuses
from roll.app.workspace import db, films, rolls
from roll.app.workspace.db import transaction
from roll.app.workspace.dictionaries import Choices
from roll.app.workspace.stock import StockItem
from roll.app.workspace.statuses import allowed
from roll.helpers.autocomplete import autocomplete_many_prompt
from roll.helpers.output import echo_lines
from roll.helpers.guards import require_archive, require_config
from roll.messages import Msg


def edit() -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        all_rolls = rolls.list_all(conn)
        if not all_rolls:
            typer.echo(str(Msg.NO_LOADED_ROLLS))
            raise typer.Exit(code=1)

        roll = _choose_roll(all_rolls)
        changes = _prompt_roll_metadata(conn, roll)
        try:
            updated = _apply(conn, roll, changes)
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)
    typer.echo(f"{Msg.ROLL_EDIT_UPDATED} {updated.loaded_at}")


def edit_list_field(
    prompt_title: str, dictionary_name: str, success_label: str
) -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        all_rolls = rolls.list_all(conn)
        if not all_rolls:
            typer.echo(str(Msg.NO_ROLLS))
            raise typer.Exit(code=1)

        selected = _choose_roll(all_rolls)
        values = autocomplete_many_prompt(prompt_title, Choices(conn, dictionary_name))
        try:
            roll = rolls.add_terms(conn, selected.id, dictionary_name, values)
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)

    typer.echo(f"{success_label}: {roll.film}")


def edit_batch(
    year: str | None,
    film: str | None,
    camera: str | None,
    status: str | None,
    set_status: str | None,
    set_camera: str | None,
    add_feature: str | None,
    add_tag: str | None,
    lens: str | None = None,
) -> None:
    config = require_config()
    split_statuses(set_status)
    filters = {
        "year": year,
        "film": film,
        "camera": camera,
        "status": status,
        "lens": lens,
    }
    changes = {
        "set_status": set_status,
        "set_camera": set_camera,
        "add_feature": add_feature,
        "add_tag": add_tag,
    }
    if not any(filters.values()) or not any(changes.values()):
        typer.echo(str(Msg.BATCH_NEEDS_FILTERS))
        raise typer.Exit(code=1)

    batch_rolls(
        config.archives,
        year=year,
        films=split_csv(film),
        cameras=split_csv(camera),
        statuses=split_statuses(status),
        lenses=split_csv(lens),
        status=set_status,
        set_camera=set_camera,
        add_features=split_csv(add_feature),
        add_tags=split_csv(add_tag),
    )


def roll_choice_label(roll: rolls.Roll) -> str:
    return f"{rolls.label(roll)} ({roll.status})"


def stock_choice_label(item: StockItem) -> str:
    # One film can have several positions; the comment and the reason tell them apart.
    label = f"{item.film} ×{item.quantity}"
    notes = [text for text in (item.comment, item.failed_comment) if text]
    return " — ".join([label, *notes])


def _choose_roll(choices: list) -> rolls.Roll | StockItem:
    """One of these rolls, or of the stock positions listed with them."""
    labels = [
        stock_choice_label(choice)
        if isinstance(choice, StockItem)
        else roll_choice_label(choice)
        for choice in choices
    ]
    # Equal labels would hide a roll; the id prefix keeps every choice reachable.
    labels = [
        f"{label} · {str(choice.id)[:8]}" if labels.count(label) > 1 else label
        for label, choice in zip(labels, choices, strict=True)
    ]
    selected_label = _prompt_choice(str(Msg.ROLL_EDIT_SELECT), labels)
    return choices[labels.index(selected_label)]


def film_details(conn, film: str):
    """An existing film as it is; a new one also needs its ISO and format."""
    if films.find(conn, film) is not None:
        return film
    while True:
        iso = prompt(f"{Msg.PROMPT_FILM_ISO}: ").strip()
        format = _prompt_choice(str(Msg.PROMPT_FILM_FORMAT), list(films.FORMATS))
        try:
            return films.check(film, iso, format)
        except ValueError as exc:
            typer.echo(str(exc))


def _prompt_enum(label: Msg, values: list[str], current: str) -> str:
    selected = _prompt_choice_panel(str(label), values, current)
    return selected if selected is not None else current


def _prompt_roll_metadata(conn, roll: rolls.Roll) -> dict:
    film = _prompt_optional_autocomplete(
        Msg.ROLL_EDIT_FILM, Choices(conn, "films"), roll.film
    )
    if film != roll.film:
        film = film_details(conn, film)
    camera = _prompt_optional_autocomplete(
        Msg.ROLL_EDIT_CAMERA, Choices(conn, "cameras"), roll.camera
    )
    status = _prompt_enum(
        Msg.ROLL_EDIT_STATUS,
        [roll.status, *allowed(roll.status, roll.failed_from)],
        roll.status,
    )
    features = _prompt_optional_many(
        Msg.ROLL_EDIT_FEATURES, Choices(conn, "features"), roll.features
    )
    keywords = _prompt_optional_many(
        Msg.ROLL_EDIT_KEYWORDS, Choices(conn, "keywords"), roll.keywords
    )
    original_source = _prompt_enum(
        Msg.ROLL_EDIT_ORIGINAL_SOURCE,
        ["negative", "slide", "print", "digital", "unknown"],
        roll.original_source,
    )
    digital_copy = _prompt_enum(
        Msg.ROLL_EDIT_DIGITAL_COPY,
        ["scan", "photo", "none", "unknown"],
        roll.digital_copy,
    )
    original_status = _prompt_enum(
        Msg.ROLL_EDIT_ORIGINAL_STATUS,
        ["present", "lost", "unknown"],
        roll.original_status,
    )
    return {
        "film": film,
        "camera": camera,
        "status": status,
        "features": features,
        "keywords": keywords,
        "original_source": original_source,
        "digital_copy": digital_copy,
        "original_status": original_status,
    }


def _apply(conn, roll: rolls.Roll, changes: dict) -> rolls.Roll:
    """Save the edited fields of one roll in one transaction."""
    changes = dict(changes)
    status = changes.pop("status")
    terms = {kind: changes.pop(kind) for kind in ("features", "keywords")}
    with transaction(conn):
        rolls.update(conn, roll.id, **changes)
        if status != roll.status:
            rolls.set_status(conn, roll.id, status)
        for kind, values in terms.items():
            rolls.add_terms(conn, roll.id, kind, values)
        return rolls.get(conn, roll.id)


def _prompt_optional_autocomplete(label: Msg, dictionary, current: str) -> str:
    value = prompt(f"{label} [{current}]: ", complete_while_typing=True).strip()
    if not value:
        return current

    choices = dictionary.read()
    for existing in choices:
        if existing.casefold() == value.casefold():
            return existing

    return dictionary.add(value)


def _prompt_optional_many(label: Msg, dictionary, current: list[str]) -> list[str]:
    choices = dictionary.read()
    value = prompt(
        f"{label} [{', '.join(current)}]: ",
        completer=FuzzyCompleter(
            WordCompleter(choices, ignore_case=True, sentence=True, match_middle=True)
        ),
        complete_while_typing=True,
    ).strip()
    if not value:
        return current

    selected: list[str] = []
    for token in [item.strip() for item in value.split(",") if item.strip()]:
        for existing in choices:
            if existing.casefold() == token.casefold():
                token = existing
                break
        else:
            token = dictionary.add(token)
        if token not in selected:
            selected.append(token)
    merged = list(current)
    for token in selected:
        if token not in merged:
            merged.append(token)
    return merged


def _prompt_choice(title: str, choices: list[str]) -> str:
    selected = _prompt_choice_panel(title, choices, choices[0] if choices else "")
    if selected is None:
        raise ValueError(Msg.NO_CHOICE)
    return selected


def _prompt_choice_panel(
    title: str, choices: list[str], current: str | None = None
) -> str | None:
    content_width = max(
        len(title),
        len(f"Current: {current}") if current is not None else 0,
        *(len(f"{index + 1}. {choice}") for index, choice in enumerate(choices)),
        24,
    )
    width = min(content_width + 4, 88)
    border = "┌" + "─" * (width - 2) + "┐"
    footer = "└" + "─" * (width - 2) + "┘"
    prompt_lines = [border, f"│ {title.ljust(width - 4)} │"]
    if current is not None:
        prompt_lines.append(
            f"│ {textwrap.shorten(f'Current: {current}', width=width - 4, placeholder='…').ljust(width - 4)} │"
        )
    prompt_lines.append("├" + "─" * (width - 2) + "┤")
    prompt_lines.extend(
        f"│ {textwrap.shorten(f'{index + 1}. {choice}', width=width - 4, placeholder='…').ljust(width - 4)} │"
        for index, choice in enumerate(choices)
    )
    prompt_lines.append(footer)
    echo_lines(prompt_lines)

    while True:
        value = prompt(f"{Msg.ROLL_EDIT_SELECT_HINT}: ").strip()
        if not value:
            return current
        if value.isdigit():
            index = int(value) - 1
            if 0 <= index < len(choices):
                return choices[index]
        if value in choices:
            return value
