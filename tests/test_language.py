import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from roll.app.workspace import archive_db, db, rolls
from roll.messages import Storage, set_language
from roll.web.server import serve_remote

RL = [sys.executable, "-c", "from roll.cli import app; app()"]
RUSSIAN = re.compile("[А-Яа-яЁё]")


class RussianConfigTests(unittest.TestCase):
    """The CLI speaks the language of its config, the web is always English."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name).resolve() / "archive"
        self.archive.mkdir()
        archive_db.create_archive(self.archive)
        config = Path(tmp.name) / ".config/roll/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text(f'lang = "RU"\narchives = ["{self.archive}"]\n')
        # BROWSER: rl web opens the page with this command instead of a real browser.
        self.env = os.environ | {"HOME": tmp.name, "BROWSER": "true"}

    def rl(self, *args):
        done = subprocess.run(
            [*RL, *args], env=self.env, text=True, capture_output=True
        )
        return done.stdout + done.stderr

    def test_the_cli_is_russian(self):
        self.assertIn("Язык", self.rl("config", "lang"))
        self.assertIn("Год:", self.rl("stats", "--help"))
        self.assertRegex(self.rl("scans", "missing"), RUSSIAN)
        # The answer to a change is already in the new language.
        self.assertNotRegex(self.rl("config", "lang", "EN"), RUSSIAN)
        self.assertNotRegex(self.rl("config", "lang"), RUSSIAN)

    def test_the_first_hint_is_in_one_language(self):
        config = Path(self.env["HOME"]) / ".config/roll/config.toml"
        config.write_text('lang = "RU"')  # no archives yet
        hint = self.rl("status")
        self.assertIn("Архив не инициализирован.", hint)
        self.assertIn("Запусти:", hint)
        config.unlink()
        hint = self.rl("status")
        self.assertIn("Run:", hint)
        self.assertNotRegex(hint, RUSSIAN)
        new = self.archive.with_name("new")
        new.mkdir()
        self.assertIn("Initialized.", self.rl("init", str(new)))

    def test_every_refusal_of_rl_web_is_english(self):
        with closing(db.connect(self.archive)) as conn:
            roll = rolls.create(
                conn, film="Gold", camera="F3", loaded_at="2025-06-02"
            ).id
        web = subprocess.Popen(
            [*RL, "web"], env=self.env, text=True, stdout=subprocess.PIPE
        )
        self.addCleanup(web.stdout.close)
        self.addCleanup(web.wait, 10)
        self.addCleanup(web.terminate)
        url = web.stdout.readline().strip()
        film = dict(film="Gold", film_iso=200, film_format="35mm")
        for path, data in (
            ("cameras", dict(name=" ")),
            ("cameras", dict(name="F3", new=True)),
            ("cameras", dict(name="F3", with_camera="F3")),
            ("lenses", dict(name=" ")),
            ("adapters", dict(lens_mount="M42", camera_mount="M42")),
            ("equipment/delete", dict(kind="cameras", name="F3")),
            ("equipment/delete", dict(kind="lenses", name="Missing")),
            ("stock", film | dict(quantity=0)),
            ("stock", film | dict(film="A · B", quantity=1)),
            ("stock", dict(film="New film", quantity=1)),
            ("stock/missing/load", dict(camera="F3", loaded_at="2025-06-02")),
            ("rolls", film | dict(camera="F3", loaded_at="tomorrow")),
            (f"rolls/{roll}", dict(loaded_at="tomorrow")),
            (f"rolls/{roll}", dict(film="Unknown film")),
            (f"rolls/{roll}/status", dict(status="archived", expected="loaded")),
            (f"rolls/{roll}/status", dict(status="processing", expected="failed")),
            (f"rolls/{roll}/scans", dict(path=str(self.archive / "missing"))),
            (f"rolls/{roll}/scans", dict(path=str(self.archive))),
            ("rolls/missing/status", dict(status="failed", expected="loaded")),
            ("preview", dict(path=str(self.archive / "missing"))),
            ("preview", dict(path=str(self.archive))),
        ):
            with self.subTest(path=path, data=data):
                self.assertNotRegex(self.refusal(url + "api/" + path, data), RUSSIAN)

    def refusal(self, url, data):
        headers = {"Content-Type": "application/json", "X-Roll": "1"}
        headers["Origin"] = url.partition("/api/")[0]
        request = Request(url, json.dumps(data).encode(), headers)
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=10)
        with caught.exception as answer:
            return json.dumps(json.load(answer), ensure_ascii=False)

    def test_rl_serve_is_english_from_its_start(self):
        self.addCleanup(set_language, "en")
        set_language("RU")
        with self.assertRaises(ValueError):
            serve_remote(self.archive, 0, "not a url")
        self.assertNotRegex(str(Storage.DB_MISSING), RUSSIAN)


if __name__ == "__main__":
    unittest.main()
