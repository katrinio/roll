import logging
from collections.abc import Iterable

import typer

from roll.app.workspace import db
from roll.messages import Storage


class _UpgradeNotice(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        text = str(Storage.DB_UPGRADED)
        extra = vars(record)  # db.upgrade() passes old, new and copy
        typer.echo(
            text.format(old=extra["old"], new=extra["new"], backup=extra["copy"]),
            err=True,
        )


_upgrade_notice = _UpgradeNotice()  # one: a logger takes the same handler only once


def show_upgrades() -> None:
    """Tell the user on stderr when an archive database is upgraded."""
    db.log.setLevel(logging.INFO)
    db.log.addHandler(_upgrade_notice)


def echo_lines(lines: Iterable[str]) -> None:
    for line in lines:
        typer.echo(str(line))


def echo_section(title: str, body: Iterable[str] = ()) -> None:
    typer.echo(str(title))
    typer.echo("")
    echo_lines(body)


def echo_list(items: Iterable[str], prefix: str = "- ") -> None:
    echo_lines(f"{prefix}{item}" for item in items)
