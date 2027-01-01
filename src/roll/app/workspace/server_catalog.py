"""The catalog rl serve keeps: the database and contact sheets stored by roll UUID.

A sheet reaches its place in three steps, so a crash at any point can be repaired:
the bytes go to a hidden temporary file, which is renamed to <uuid>.jpg.new inside the
database transaction, and to <uuid>.jpg after the commit. recover() finishes a pending
sheet whose roll exists and deletes one whose roll does not.
"""

import io
import logging
import os
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image

from roll.app.workspace import db, rolls, stock
from roll.app.workspace.db import transaction
from roll.filesystem import contact_sheet, stored_sheet as sheet_file
from roll.messages import Storage

log = logging.getLogger(__name__)
MAX_SHEET_BYTES = 15 * 2**20
MAX_SHEET_SIDE = 20_000
PENDING = ".jpg.new"


def folder(root: Path) -> Path:
    return root / ".roll" / "sheets"


def check_jpeg(data: bytes) -> None:
    if len(data) > MAX_SHEET_BYTES:
        raise ValueError("The contact sheet is larger than 15 MB.")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > MAX_SHEET_SIDE:
                raise ValueError("The contact sheet is too large.")
            image.verify()
    except OSError, Image.DecompressionBombError:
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
    except BaseException as exc:
        Path(out.name).unlink(missing_ok=True)
        if isinstance(exc, rolls.Repeated):
            _finish(root, exc.roll.id)
        elif pending:
            pending.unlink(missing_ok=True)
        raise
    # Committed. If this rename fails, the old sheet stays and recover() finishes the job.
    _finish(root, roll.id)
    return roll


def _finish(root: Path, roll_id: str) -> None:
    target = sheet_file(root, roll_id)
    try:
        os.replace(target.with_suffix(PENDING), target)
    except FileNotFoundError:  # the same request, sent twice, was here first
        if not target.is_file():
            raise


def holds(root: Path, roll_id: str, data: bytes) -> bool:
    """Whether data is the sheet of the roll, also one that waits for its last step."""
    target = sheet_file(root, roll_id)
    return any(
        path.is_file() and path.read_bytes() == data
        for path in (target.with_suffix(PENDING), target)
    )


@contextmanager
def deleting(conn: sqlite3.Connection, root: Path, roll_id: str):
    """Keep the sheet recoverable until the database commits the deletion."""
    target = sheet_file(root, roll_id)
    pending = target.with_suffix(".deleting")
    staged = False
    try:
        with transaction(conn):
            yield
            if target.with_suffix(PENDING).exists() or pending.exists():
                raise rolls.StatusChanged(
                    "The contact sheet is being updated. Try again later."
                )
            if target.is_file():
                os.replace(target, pending)
                staged = True
    except BaseException:
        if staged:
            os.replace(pending, target)
        raise
    if staged:
        try:
            pending.unlink()
        except OSError:
            log.exception("Contact sheet cleanup deferred until recovery")


def recover(conn: sqlite3.Connection, root: Path) -> None:
    target_dir = folder(root)
    if not target_dir.is_dir():
        return
    for pending in target_dir.glob("*.deleting"):
        try:
            rolls.get(conn, pending.stem)
        except LookupError:
            pending.unlink()
        else:
            os.replace(pending, sheet_file(root, pending.stem))
    for part in target_dir.glob(".*.part"):
        part.unlink()
    for pending in target_dir.glob("*" + PENDING):
        roll_id = pending.name.removesuffix(PENDING)
        try:
            with transaction(conn):
                rolls.finish(conn, roll_id)
        except LookupError, ValueError:
            pending.unlink()  # the transaction that named it never committed
            log.warning("Interrupted contact sheet removed", extra={"roll_id": roll_id})
            continue
        os.replace(pending, sheet_file(root, roll_id))
        log.warning("Interrupted contact sheet finished", extra={"roll_id": roll_id})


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
            image = contact_sheet(archive, roll.scans_dir)
            if image:
                shutil.copy2(image, sheet_file(partial, roll.id))
                sheets += 1
        os.rename(partial, target)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return len(items), sheets, positions
