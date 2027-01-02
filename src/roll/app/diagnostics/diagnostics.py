from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import tomllib

from roll.filesystem import find_roll_folders
from roll.app.workspace import archive_db, db, rolls, scans
from roll.app.config import CONFIG_FILE, Config, archive_paths
from roll.messages import Doctor, Storage


class DoctorText:
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class DoctorIssue:
    level: str
    message: str
    archive: Path | None = None


@dataclass(frozen=True)
class DoctorReport:
    issues: list[DoctorIssue]
    recoverable: list[Path]  # archives with unfinished moves or temporary data

    @property
    def has_errors(self) -> bool:
        return any(issue.level == DoctorText.ERROR for issue in self.issues)


def run_doctor(config: Config) -> DoctorReport:
    """Read-only: takes no lock and changes nothing."""
    issues: list[DoctorIssue] = []
    recoverable: list[Path] = []

    global_issues = _check_global_config()
    issues.extend(global_issues)
    no_global_config = any(
        issue.message.startswith(
            (Doctor.GLOBAL_CONFIG_MISSING, Doctor.GLOBAL_CONFIG_INVALID)
        )
        for issue in global_issues
    )

    if not config.archives and not no_global_config:
        issues.append(DoctorIssue(DoctorText.ERROR, Doctor.NO_ARCHIVES))
        return DoctorReport(issues=issues, recoverable=recoverable)

    for archive in config.archives:
        if archive.exists() and not archive.is_dir():
            issues.append(
                DoctorIssue(
                    DoctorText.ERROR,
                    f"{Doctor.ARCHIVE_NOT_DIRECTORY} {archive}",
                    archive,
                )
            )
            continue
        archive_issues, needs_recovery = _check_archive(archive)
        issues.extend(archive_issues)
        if needs_recovery:
            recoverable.append(archive)

    return DoctorReport(issues=issues, recoverable=recoverable)


def _check_global_config() -> list[DoctorIssue]:
    if not CONFIG_FILE.exists():
        return [
            DoctorIssue(
                DoctorText.ERROR, f"{Doctor.GLOBAL_CONFIG_MISSING} {CONFIG_FILE}"
            )
        ]

    try:
        data = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        archive_paths(data)
    except Exception as exc:
        return [
            DoctorIssue(
                DoctorText.ERROR,
                f"{Doctor.GLOBAL_CONFIG_INVALID} {CONFIG_FILE} ({exc})",
            )
        ]

    issues: list[DoctorIssue] = []
    if "lang" not in data:
        issues.append(
            DoctorIssue(DoctorText.WARNING, str(Doctor.LANGUAGE_NOT_EXPLICIT))
        )
    else:
        lang = str(data.get("lang", "")).upper()
        if lang not in {"EN", "RU"}:
            issues.append(
                DoctorIssue(
                    DoctorText.WARNING,
                    f"{Doctor.LANGUAGE_INVALID} {lang or data.get('lang', '')}",
                )
            )

    archives = data.get("archives") or []
    seen: set[str] = set()
    duplicates: list[str] = []
    for archive in archives:
        value = str(archive)
        if value in seen:
            duplicates.append(value)
        else:
            seen.add(value)
    if duplicates:
        issues.append(
            DoctorIssue(
                DoctorText.WARNING,
                f"{Doctor.GLOBAL_CONFIG_DUPLICATE_ARCHIVES} {', '.join(sorted(set(duplicates)))}",
            )
        )

    return issues


def _check_archive(archive: Path) -> tuple[list[DoctorIssue], bool]:
    def issue(level, title, item=""):
        return DoctorIssue(level, f"{title} {item}".strip(), archive)

    if not archive.exists():
        return [issue(DoctorText.ERROR, Doctor.ARCHIVE_MISSING, archive)], False
    current = archive_db.state(archive)
    if current != "ready":
        message = (
            Storage.LEGACY_ARCHIVE if current == "legacy" else Storage.NOT_INITIALIZED
        )
        return [issue(DoctorText.ERROR, str(message).format(path=archive))], False
    try:
        with closing(db.connect(archive)) as conn:
            all_rolls = rolls.list_all(conn)
            moves = conn.execute("SELECT roll_id, src, dst FROM fs_moves").fetchall()
            misplaced = scans.misplaced(conn, archive)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return [
            issue(DoctorText.ERROR, Doctor.DB_UNUSABLE, f"{archive} ({exc})")
        ], False

    issues = []
    # Each roll is in at most one state: an unfinished move hides the others.
    moving = {roll_id for roll_id, _, _ in moves}
    for _, src, dst in moves:
        issues.append(
            issue(DoctorText.ERROR, Doctor.MOVE_UNFINISHED, f"{src} -> {dst}")
        )
    for roll in all_rolls:
        if roll.id in moving or not roll.scans_dir:
            continue
        if not (archive / roll.scans_dir).is_dir():
            issues.append(
                issue(DoctorText.WARNING, Doctor.FOLDER_MISSING, roll.scans_dir)
            )
    linked = {roll.scans_dir for roll in all_rolls if roll.scans_dir}
    linked |= {dst for _, _, dst in moves}
    for folder in find_roll_folders(archive):
        relative = folder.relative_to(archive).as_posix()
        if relative not in linked:
            issues.append(issue(DoctorText.WARNING, Doctor.FOLDER_UNLINKED, relative))
    for roll in misplaced:
        if roll.id not in moving:
            issues.append(
                issue(
                    DoctorText.WARNING,
                    Doctor.ROLL_LOADED_AT_MISMATCH,
                    f"{roll.scans_dir} -> {roll.loaded_at}",
                )
            )

    leftovers = _leftovers(archive, {src for _, src, _ in moves})
    for path in leftovers:
        issues.append(issue(DoctorText.WARNING, Doctor.TEMP_LEFTOVER, path))
    without_folder = sum(1 for roll in all_rolls if not roll.scans_dir)
    if without_folder:
        issues.append(
            issue(DoctorText.INFO, Doctor.ROLLS_WITHOUT_FOLDER, without_folder)
        )
    old_files = sum(1 for f in find_roll_folders(archive) if (f / "roll.toml").exists())
    if old_files:
        issues.append(issue(DoctorText.INFO, Doctor.LEGACY_FILES, old_files))
    issues.extend(_check_naming(archive))
    return issues, bool(moves or leftovers)


def _leftovers(archive: Path, used: set[str]) -> list[str]:
    """Temporary data of operations that died: what doctor --fix deletes."""
    tmp = archive / scans.TMP
    found = [
        entry.relative_to(archive).as_posix()
        for entry in (sorted(tmp.iterdir()) if tmp.is_dir() else ())
    ]
    found = [path for path in found if path not in used]
    for name in ("roll.db.tmp", "roll.db.tmp-journal"):
        if (archive / ".roll" / name).exists():
            found.append(f".roll/{name}")
    return found


def _check_naming(archive: Path) -> list[DoctorIssue]:
    issues: list[DoctorIssue] = []
    year_pattern = re.compile(r"^\d{4}$")
    # reserve() adds -2, -3... when MM-DD is taken.
    roll_pattern = re.compile(r"^\d{2}-\d{2}(-[1-9]\d*)?$")

    for year_dir in archive.iterdir():
        if not year_dir.is_dir() or not year_pattern.match(year_dir.name):
            continue
        for roll_dir in year_dir.iterdir():
            if roll_dir.is_dir() and not roll_pattern.match(roll_dir.name):
                issues.append(
                    DoctorIssue(
                        DoctorText.WARNING,
                        f"{Doctor.SUSPICIOUS_ROLL} {roll_dir.name}",
                        archive,
                    )
                )

    return issues
