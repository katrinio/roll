import shutil
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from roll.app.workspace import db

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@contextmanager
def running(case: unittest.TestCase):
    """The set-up of a TestCase, for a fixture of tests written as functions."""
    try:
        case.setUp()
        yield case
        case.tearDown()
    finally:
        assert case.doCleanups(), "a cleanup of the case failed"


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


PUBLIC = "https://roll.example.test"


def server_settings(**changes):
    from roll.web import auth

    values = dict(public_url=PUBLIC, client_id="123")
    return auth.Settings(**{**values, "client_secret": "client-secret", **changes})


def sign_in(data: Path, client, settings, sub="me", telegram_id=1, owner=True):
    """Register a Telegram identity and give client the cookie of a new session."""
    from contextlib import closing

    from roll.app.workspace import accounts
    from roll.web import auth

    with closing(accounts.connect(data)) as conn:
        user = accounts.sign_in(
            conn,
            telegram_sub=sub,
            telegram_id=telegram_id,
            name=sub,
            username=None,
            limit=5,
            daily_limit=3,
            owner=owner,
        )
    client.cookies.set(settings.session_cookie, auth.start_session(data, user.id))
    return user
