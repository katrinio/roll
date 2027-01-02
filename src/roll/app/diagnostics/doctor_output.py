from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from typer import echo

from roll.app.diagnostics.diagnostics import (
    Doctor,
    DoctorIssue,
    DoctorReport,
    run_doctor,
)
from roll.app.workspace import db, scans
from roll.app.config import Config, load_config, set_lang
from roll.app.workspace.lock import ArchiveBusy
from roll.helpers.formatting import highlight_cli_names
from roll.helpers.output import echo_lines
from roll.messages import Msg


DOCTOR_MESSAGE_PREFIXES = (
    Doctor.ARCHIVE_MISSING,
    Doctor.DB_UNUSABLE,
    Doctor.MOVE_UNFINISHED,
    Doctor.FOLDER_MISSING,
    Doctor.FOLDER_UNLINKED,
    Doctor.ROLL_LOADED_AT_MISMATCH,
    Doctor.TEMP_LEFTOVER,
    Doctor.ROLLS_WITHOUT_FOLDER,
    Doctor.LEGACY_FILES,
    Doctor.SUSPICIOUS_YEAR,
    Doctor.SUSPICIOUS_ROLL,
)
RECOVERY = (Doctor.MOVE_UNFINISHED, Doctor.TEMP_LEFTOVER)


@dataclass(frozen=True)
class DoctorSection:
    title: str
    issues: list[DoctorIssue]


def render_doctor(fix: bool = False, verbose: bool = False) -> int:
    try:
        config = load_config()
    except FileNotFoundError, ValueError:  # run_doctor reports what is wrong with it
        config = Config(archives=[])
    report = run_doctor(config)

    if not report.issues:
        echo(str(Doctor.OK))
        return 0

    global_issues = [issue for issue in report.issues if issue.archive is None]
    workspace_issues = [issue for issue in report.issues if issue.archive is not None]

    sections: list[DoctorSection] = []
    if global_issues:
        sections.append(DoctorSection("Global config", global_issues))
    sections.extend(_workspace_sections(workspace_issues))

    _render_sections(sections)
    if _render_fix_summaries(report, fix, verbose):
        report = run_doctor(config)  # the exit code reflects what is left
    return 1 if report.has_errors else 0


def _render_section(title: str, issues: list) -> None:
    echo(title)

    printed = False
    for level, prefix in (
        ("error", Doctor.ERROR_PREFIX),
        ("warning", Doctor.WARN_PREFIX),
        ("info", Doctor.INFO_PREFIX),
    ):
        groups: dict[str, list[str]] = {}
        order: list[str] = []
        for issue in issues:
            if issue.level == level:
                group_title, item = _split_message(issue.message)
                _append_group(groups, order, group_title, [item])
        if order:
            if printed:
                echo_lines([""])
            _echo_block(prefix, order, groups)
            printed = True


def _workspace_sections(issues: list[DoctorIssue]) -> list[DoctorSection]:
    archives: list[Path | None] = []
    for issue in issues:
        if issue.archive not in archives:
            archives.append(issue.archive)
    return [
        DoctorSection(
            f"Workspace {archive}",
            [issue for issue in issues if issue.archive == archive],
        )
        for archive in archives
    ]


def _render_sections(sections: list[DoctorSection]) -> None:
    for index, section in enumerate(sections):
        if index:
            echo_lines([""])
        _render_section(section.title, section.issues)


def _render_fix_summaries(report: DoctorReport, fix: bool, verbose: bool) -> bool:
    """Show what --fix can do and do it. True if anything was applied."""
    fixers: list[tuple[str, list[str], Callable[[bool], None]]] = []
    recovery = [
        issue.message for issue in report.issues if issue.message.startswith(RECOVERY)
    ]
    if recovery:
        fixers.append(
            (
                Msg.DOCTOR_CAN_FIX,
                recovery,
                lambda verbose: _apply_recovery(report.recoverable),
            )
        )
    if fix and any(
        issue.message.startswith(str(Doctor.LANGUAGE_INVALID))
        for issue in report.issues
    ):
        fixers.append(
            (Msg.DOCTOR_CAN_FIX, [str(Doctor.LANGUAGE_INVALID)], _apply_language_fix)
        )

    if fixers:
        echo_lines([""])
        echo("Fixes")

    for title, items, fixer in fixers:
        echo(highlight_cli_names(f"{title} {len(items)}"))
        visible = items if verbose else items[:5]
        echo_lines([f"  {item}" for item in visible])
        if not verbose and len(items) > 5:
            echo(f"  {Msg.STATS_MORE.format(count=len(items) - 5)}")
        if fix:
            fixer(verbose)
    return fix and bool(fixers)


def _apply_language_fix(verbose: bool) -> None:
    set_lang("EN")


def _apply_recovery(archives: list[Path]) -> None:
    # Moves that cannot be finished keep their row and temporary data for a retry.
    for archive in archives:
        try:
            with closing(db.connect(archive)) as conn:
                unresolved = scans.recover(conn, archive)
        except (ArchiveBusy, OSError) as exc:
            echo(f"  {archive}: {exc}")
            continue
        for move in unresolved:
            echo(f"  {Doctor.MOVE_UNRESOLVED} {move.src} -> {move.dst} ({move.reason})")
    echo("Fixes applied.")


def _append_group(
    groups: dict[str, list[str]],
    order: list[str],
    title: str,
    items: list[str],
) -> None:
    if title not in groups:
        groups[title] = []
        order.append(title)
    groups[title].extend(items)


def _split_message(message: str) -> tuple[str, str]:
    for prefix in DOCTOR_MESSAGE_PREFIXES:
        if message.startswith(prefix):
            return prefix, message.removeprefix(prefix).strip()
    return "", message


def _echo_block(prefix: str, order: list[str], groups: dict[str, list[str]]) -> None:
    total = sum(len(groups[title]) for title in order)
    echo(highlight_cli_names(f"{prefix} {total}"))
    for title in order:
        items = groups[title]
        if len(items) == 1 and title:
            echo(f"  {_group_title(title)} {items[0]}")
        elif title:
            echo(f"  {_group_title(title)} {len(items)}")
        else:
            echo(f"  {items[0]}")
        if len(items) > 1:
            echo_lines([f"    {item}" for item in items])


def _group_title(title: str) -> str:
    return title if title.endswith(":") else f"{title}:"
