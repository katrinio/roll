from __future__ import annotations

from contextlib import closing
from datetime import date

import typer
from prompt_toolkit import prompt
from prompt_toolkit.completion import FuzzyCompleter, WordCompleter

from roll.app.workspace import db, rolls, stock
from roll.app.workspace.dictionaries import Choices
from roll.app.workspace.stock import StockItem
from roll.helpers.autocomplete import autocomplete_many_prompt, autocomplete_prompt
from roll.helpers.guards import require_archive, require_config
from roll.helpers.output import echo_lines
from roll.messages import Msg
from roll.app.flows.stock_edit import _choose_roll, film_details


def add() -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        film = autocomplete_prompt(str(Msg.PROMPT_FILM), Choices(conn, "films"))
        film = film_details(conn, film)
        quantity = typer.prompt(str(Msg.PROMPT_QUANTITY), type=int)
        if quantity <= 0:
            typer.echo(str(Msg.INVALID_QUANTITY))
            raise typer.Exit(code=1)

        try:
            stock.add(conn, film, quantity)
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)


def load(manual: bool) -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        selected = None
        if not manual:
            items = stock.items(conn)
            if not items:
                typer.echo(str(Msg.STOCK_EMPTY_MANUAL))
                raise typer.Exit(code=1)
            selected = _choose_stock_item(items)
            film = selected.film
        else:
            film = autocomplete_prompt(str(Msg.PROMPT_FILM), Choices(conn, "films"))
            film = film_details(conn, film)
        camera = autocomplete_prompt(str(Msg.PROMPT_CAMERA), Choices(conn, "cameras"))
        loaded_at = _prompt_loaded_at()
        features = autocomplete_many_prompt(
            str(Msg.VOCAB_FEATURES), Choices(conn, "features")
        )
        keywords = autocomplete_many_prompt(
            str(Msg.VOCAB_KEYWORDS), Choices(conn, "keywords")
        )
        values = dict(
            camera=camera, loaded_at=loaded_at, features=features, keywords=keywords
        )
        # One transaction: the stock goes down only if the roll is created.
        while True:
            try:
                if selected is None:
                    roll = rolls.create(conn, film=film, **values)
                else:
                    roll = rolls.load_from_stock(conn, selected.id, **values)
                break
            except stock.StockGone as exc:
                # Another session took the last film of this position meanwhile.
                typer.echo(str(exc))
                items = stock.items(conn)
                if not items:
                    typer.echo(str(Msg.STOCK_EMPTY_MANUAL))
                    raise typer.Exit(code=1)
                _echo_stock(items)
                selected = _choose_stock_item(items)
            except ValueError as exc:
                typer.echo(str(exc))
                raise typer.Exit(code=1)

    typer.echo(f"{Msg.LOAD_SUCCESS} {roll.film}")
    typer.echo(str(Msg.LOAD_SCANS_HINT))


def process(status: str, label: str) -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        loaded = [roll for roll in rolls.list_all(conn) if roll.status == "loaded"]
        if not loaded:
            typer.echo(str(Msg.NO_LOADED_ROLLS))
            raise typer.Exit(code=1)

        selected = _choose_roll(loaded)
        try:
            roll = rolls.set_status(conn, selected.id, status)
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1)

    typer.echo(f"{label}: {roll.film}")


def list_stock() -> None:
    archive = require_archive(require_config())
    with closing(db.connect(archive)) as conn:
        items = stock.items(conn)

    if not items:
        typer.echo(str(Msg.STOCK_EMPTY))
        return
    _echo_stock(items)


def _echo_stock(items: list[StockItem]) -> None:
    echo_lines([Msg.STOCK_HEADER])
    for item in items:
        line = f"{item.film:<20} ×{item.quantity}"
        typer.echo(f"{line}  {item.comment}" if item.comment else line)


def _prompt_loaded_at() -> str:
    value = typer.prompt(str(Msg.PROMPT_LOAD_DATE))
    normalized = value.strip().split("T", 1)[0].split(" ", 1)[0]
    try:
        return date.fromisoformat(normalized).isoformat()
    except ValueError as exc:
        typer.echo(str(Msg.INVALID_DATE))
        raise typer.Exit(code=1) from exc


def _choose_stock_item(items: list[StockItem]) -> StockItem:
    labels = [_stock_label(item) for item in items]
    completer = FuzzyCompleter(
        WordCompleter(labels, ignore_case=True, sentence=True, match_middle=True)
    )

    while True:
        value = prompt(
            str(Msg.PROMPT_MANUAL_FILM),
            completer=completer,
            complete_while_typing=True,
        ).strip()
        if not value:
            continue

        selected = _resolve_stock_choice(items, value)
        if selected is not None:
            return selected

        typer.echo(str(Msg.CHOOSE_STOCK))


def _resolve_stock_choice(items: list[StockItem], candidate: str) -> StockItem | None:
    normalized = _normalize_choice(candidate)

    exact_film_matches = [
        item for item in items if item.film.casefold() == candidate.casefold()
    ]
    if len(exact_film_matches) == 1:
        return exact_film_matches[0]

    exact_label_matches = [
        item for item in items if _stock_label(item).casefold() == candidate.casefold()
    ]
    if len(exact_label_matches) == 1:
        return exact_label_matches[0]

    fuzzy_matches = [
        item for item in items if normalized in _normalize_choice(_stock_label(item))
    ]
    if len(fuzzy_matches) == 1:
        return fuzzy_matches[0]

    return None


def _normalize_choice(value: str) -> str:
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _stock_label(item: StockItem) -> str:
    # One film can have several positions; the comment tells them apart.
    label = f"{item.film} ×{item.quantity}"
    return f"{label} — {item.comment}" if item.comment else label
