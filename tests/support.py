import tempfile
import unittest
from pathlib import Path

from PIL import Image

from roll.app.workspace import db


class ArchiveCase(unittest.TestCase):
    """A temporary archive with a fresh database."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "archive"
        (self.archive / ".roll").mkdir(parents=True)
        db.create(db.db_path(self.archive)).close()
        self.conn = self.connect()

    def connect(self):
        conn = db.connect(self.archive)
        self.addCleanup(conn.close)
        return conn


def scan(path: Path, color="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (12, 8), color).save(path)
    return path
