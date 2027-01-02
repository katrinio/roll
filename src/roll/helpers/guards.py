from pathlib import Path

import typer

from roll.app.workspace.archive_db import state
from roll.app.config import Config, load_config
from roll.helpers.formatting import highlight_cli_names
from roll.messages import Msg, Storage


def read_config() -> Config | None:
    """None without archives. Stops at a config that cannot be read, so nothing overwrites it."""
    try:
        return load_config()
    except FileNotFoundError:
        return None
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1)


def require_config() -> Config:
    config = read_config()
    if config is None:
        typer.echo(highlight_cli_names(Msg.UNINITIALIZED_NOTICE))
        raise typer.Exit(code=1)
    return config


def require_directory(path: Path, message: str) -> Path:
    resolved_path = path.expanduser().resolve()

    if not resolved_path.exists() or not resolved_path.is_dir():
        typer.echo(f"{message} {resolved_path}")
        raise typer.Exit(code=1)

    return resolved_path


def require_ready(archive: Path) -> Path:
    """Stop unless the archive has a database: the entry check of every archive command."""
    current = state(archive)
    if current == "legacy":
        typer.echo(str(Storage.LEGACY_ARCHIVE))
        raise typer.Exit(code=1)
    if current == "missing":
        typer.echo(str(Storage.NOT_INITIALIZED).format(path=archive))
        raise typer.Exit(code=1)
    return archive


def require_archive(config: Config) -> Path:
    return require_ready(select_archive(config))


def select_archive(config: Config) -> Path:
    if not config.archives:
        typer.echo(highlight_cli_names(Msg.UNINITIALIZED_NOTICE))
        raise typer.Exit(code=1)
    current = Path.cwd().resolve()
    for archive in config.archives:
        try:
            current.relative_to(archive.resolve())
        except ValueError:
            continue
        return archive
    return config.archives[0]


def require_current_archive(config: Config) -> Path:
    if not config.archives:
        typer.echo(highlight_cli_names(Msg.UNINITIALIZED_NOTICE))
        raise typer.Exit(code=1)

    current = Path.cwd().resolve()
    for archive in config.archives:
        try:
            current.relative_to(archive.resolve())
        except ValueError:
            continue
        return require_ready(archive)

    typer.echo(highlight_cli_names(Msg.UNINITIALIZED_NOTICE))
    raise typer.Exit(code=1)
