"""The film lifecycle: one table of transitions for the web and the CLI.

available -> loaded -> processing -> archived, one step back as a correction, and failed
from any stage. Available film is stock, not a roll: see stock.fail()."""

from __future__ import annotations

from pathlib import Path

from roll.filesystem import contact_sheet, stored_sheet

STAGES = ("loaded", "processing", "archived")
VALID_STATUSES = (*STAGES, "failed")
WITH_SHEET = ("processing", "archived")  # sheets are built and retitled on their own
TRANSITIONS = {
    "available": ("loaded", "failed"),
    "loaded": ("processing", "failed"),
    "processing": ("loaded", "archived", "failed"),
    "archived": ("processing", "failed"),
}


def allowed(status: str, failed_from: str | None = None) -> tuple[str, ...]:
    """Where a film can go. A failed one goes back to where it was, or to a stage the
    user chooses when that is unknown: it failed before schema 5."""
    if status == "failed":
        return (failed_from,) if failed_from else STAGES
    return TRANSITIONS[status]


def from_processed(archive: Path, roll_id: str | None, scans_dir: str | None) -> str:
    """What processed of schema 4 and export format 3 means now. It covered both the wait
    for scans and a finished roll; the archive listed those with a contact sheet."""
    found = contact_sheet(archive, scans_dir) or (
        roll_id and stored_sheet(archive, roll_id).is_file()
    )
    return "archived" if found else "processing"
