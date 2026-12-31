import uuid
from pathlib import Path

SHEET_NAME = "contact-sheet.jpg"


def contact_sheet(root: Path, scans_dir: str | None) -> Path | None:
    """The contact sheet of a roll folder, if it is a regular file in a regular folder."""
    if not scans_dir:
        return None
    folder = root / scans_dir
    image = folder / SHEET_NAME
    if folder.is_symlink() or folder.parent.is_symlink() or image.is_symlink():
        return None
    return image if image.is_file() else None


def stored_sheet(root: Path, roll_id: str) -> Path:
    """Where rl serve keeps the contact sheet of a roll."""
    # A UUID check keeps any request value from naming a path outside the folder.
    return root / ".roll" / "sheets" / f"{uuid.UUID(roll_id)}.jpg"


def find_roll_folders(archive: Path) -> list[Path]:
    year_dirs = sorted(
        path
        for path in archive.iterdir()
        if path.is_dir() and path.name.isdigit() and len(path.name) == 4
    )

    roll_folders: list[Path] = []

    for year_dir in year_dirs:
        roll_folders.extend(
            sorted(
                path
                for path in year_dir.iterdir()
                if path.is_dir() and path.name != ".roll"
            )
        )

    return roll_folders


def count_photo_files(folder: Path) -> int:
    if not folder.exists():
        return 0

    return sum(
        1
        for path in folder.rglob("*")
        if path.name.casefold() != SHEET_NAME
        and path.is_file()
        and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff"}
    )


def build_archive_tree(archive: Path) -> list[str]:
    lines: list[str] = []
    year_dirs = sorted(
        path
        for path in archive.iterdir()
        if path.is_dir() and path.name.isdigit() and len(path.name) == 4
    )

    for year_dir in year_dirs:
        lines.append(year_dir.name)
        roll_folders = sorted(
            path
            for path in year_dir.iterdir()
            if path.is_dir() and path.name != ".roll"
        )
        for index, roll_dir in enumerate(roll_folders):
            connector = "└──" if index == len(roll_folders) - 1 else "├──"
            lines.append(f"  {connector} {roll_dir.name}")

    return lines
