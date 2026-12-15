"""The catalog rl serve keeps: the database and contact sheets stored by roll UUID.

A sheet reaches its place in three steps, so a crash at any point can be repaired:
the bytes go to a hidden temporary file, which is renamed to <uuid>.jpg.new inside the
database transaction, and to <uuid>.jpg after the commit. recover() finishes a pending
sheet whose roll exists and deletes one whose roll does not.
"""

import io
import os
import shutil
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from roll.app.archive.web_rolls import sheet_path
from roll.app.workspace import db, rolls, stock
from roll.app.workspace.db import transaction
from roll.messages import Storage

MAX_SHEET_BYTES = 15 * 2**20
MAX_SHEET_SIDE = 20_000
PENDING = ".jpg.new"


def folder(root: Path) -> Path:
    return root / ".roll" / "sheets"


def sheet_file(root: Path, roll_id: str) -> Path:
    # A UUID check keeps any request value from naming a path outside the folder.
    return folder(root) / f"{uuid.UUID(roll_id)}.jpg"


def check_jpeg(data: bytes) -> None:
    if len(data) > MAX_SHEET_BYTES:
        raise ValueError("The contact sheet is larger than 15 MB.")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > MAX_SHEET_SIDE:
                raise ValueError("The contact sheet is too large.")
            image.verify()
    except (OSError, Image.DecompressionBombError):
        raise ValueError("The contact sheet is not a readable JPEG.") from None


def store(conn: sqlite3.Connection, root: Path, data: bytes, apply) -> rolls.Roll:
    """Save the roll change made by apply(conn) and its sheet as one step."""
    check_jpeg(data)
    target_dir = folder(root)
    target_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=target_dir, prefix=".", suffix=".part", delete=False
    ) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    pending = None
    try:
        with transaction(conn):
            roll = apply(conn)
            pending = sheet_file(root, roll.id).with_suffix(PENDING)
            os.replace(out.name, pending)
    except BaseException:
        Path(out.name).unlink(missing_ok=True)
        if pending:
            pending.unlink(missing_ok=True)
        raise
    # Committed. If this rename fails, the old sheet stays and recover() finishes the job.
    os.replace(pending, sheet_file(root, roll.id))
    return roll


def processed(conn: sqlite3.Connection, roll_id: str) -> rolls.Roll:
    """A roll gets a sheet once it is developed: a loaded roll becomes processed."""
    roll = rolls.get(conn, roll_id)
    return (
        rolls.set_status(conn, roll_id, "processed")
        if roll.status == "loaded"
        else roll
    )


def recover(conn: sqlite3.Connection, root: Path) -> None:
    target_dir = folder(root)
    if not target_dir.is_dir():
        return
    for part in target_dir.glob(".*.part"):
        part.unlink()
    for pending in target_dir.glob("*" + PENDING):
        roll_id = pending.name.removesuffix(PENDING)
        try:
            with transaction(conn):
                processed(conn, roll_id)
        except (LookupError, ValueError):
            pending.unlink()  # the transaction that named it never committed
            continue
        os.replace(pending, sheet_file(root, roll_id))


def publish(archive: Path, target: Path) -> tuple[int, int, int]:
    """Copy the catalog of a local archive into a new folder for rl serve.

    Only the database and existing contact sheets are copied, never scans."""
    if target.exists():
        raise ValueError(str(Storage.PUBLISH_TARGET_EXISTS).format(path=target))
    partial = target.with_name(f".{target.name}.partial")
    if partial.exists():
        raise ValueError(str(Storage.PUBLISH_TARGET_EXISTS).format(path=partial))
    try:
        folder(partial).mkdir(parents=True)
        with closing(db.connect(archive)) as source:
            with closing(sqlite3.connect(db.db_path(partial))) as copy:
                source.backup(copy)
            items = rolls.list_all(source)
            positions = len(stock.items(source))
        sheets = 0
        for roll in items:
            image = sheet_path(archive, roll)
            if image:
                shutil.copy2(image, sheet_file(partial, roll.id))
                sheets += 1
        os.rename(partial, target)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return len(items), sheets, positions
