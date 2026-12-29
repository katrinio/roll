from roll.messages import Msg
from typer import echo

from roll.helpers.output import echo_lines


def render_search_results(results) -> None:
    if not results:
        return

    echo_lines([Msg.SEARCH_HEADER, ""])

    for archive, roll in results:
        echo_lines(
            [
                f"{roll.loaded_at} — {roll.name or roll.film}",
                f"{Msg.SEARCH_CAMERA} {roll.camera}",
            ]
        )

        if roll.lenses:
            echo(f"{str(Msg.SEARCH_LENSES)} {', '.join(roll.lenses)}")

        if roll.features:
            echo(f"{str(Msg.SEARCH_FEATURES)} {', '.join(roll.features)}")

        if roll.keywords:
            echo(f"{str(Msg.SEARCH_TAGS)} {', '.join(roll.keywords)}")

        if roll.comment:
            echo(f"{str(Msg.SEARCH_NOTE)} {roll.comment}")

        folder = archive / roll.scans_dir if roll.scans_dir else "—"
        echo_lines([f"{Msg.SEARCH_FOLDER} {folder}", ""])
