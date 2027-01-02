from __future__ import annotations

from pathlib import Path

import typer

from roll.app.config import (
    CONFIG_DIR,
    CONFIG_FILE,
    Config,
    save_config,
    set_lang,
)
from roll.app.workspace.archive_db import LegacyArchive, create_archive
from roll.app.workspace.lock import ArchiveBusy
from roll.helpers.formatting import highlight_cli_names
from roll.helpers.guards import read_config, require_config, require_directory
from roll.helpers.output import echo_lines, echo_section
from roll.messages import Msg, Storage
from roll.version import get_latest_version, get_version, is_outdated


def version() -> None:
    current = get_version()
    typer.echo(current)
    latest = get_latest_version()
    if latest and is_outdated(current=current, latest=latest):
        typer.echo(
            f"New version available: {latest}. "
            "Update using your package manager or reinstall from source."
        )
    raise typer.Exit()


def init(archive: Path) -> None:
    archive = require_directory(archive, Msg.ARCHIVE_MISSING)
    config = read_config() or Config(archives=[])
    try:
        created = create_archive(archive)
    except LegacyArchive:
        # Registered anyway, so that rl migrate can find it on this computer.
        _register(config, archive)
        typer.echo(str(Storage.LEGACY_ARCHIVE))
        raise typer.Exit(code=1)
    except ArchiveBusy as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)
    _register(config, archive)

    if created:
        typer.echo(highlight_cli_names(Msg.CLI_INITIALIZED))
    else:
        typer.echo(str(Storage.ALREADY_INITIALIZED))
    echo_lines([f"Archive: {archive}", f"Config:  {CONFIG_FILE}"])


def _register(config: Config, archive: Path) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    archives = list(dict.fromkeys([*config.archives, archive]))
    save_config(Config(archives=archives, lang=config.lang))


def update() -> None:
    typer.echo(str(Msg.UPDATE_USE_PACKAGE_MANAGER))
    raise typer.Exit(code=1)


def config() -> None:
    config = require_config()
    echo_section(
        Msg.CONFIG_HEADER,
        [f"{Msg.ARCHIVE_HEADER} {archive}" for archive in config.archives],
    )


def config_lang(lang: str | None) -> None:
    config = require_config()

    if lang is None:
        typer.echo(f"{Msg.LANGUAGE} {config.lang}")
        return

    normalized = lang.upper()
    if normalized not in {"EN", "RU"}:
        typer.echo(str(Msg.ALLOWED_VALUES))
        raise typer.Exit(code=1)

    updated = set_lang(normalized)
    typer.echo(f"{Msg.LANGUAGE_SET_TO} {updated.lang}")
