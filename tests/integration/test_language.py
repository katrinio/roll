import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from roll.app.workspace import accounts, archive_db, db, rolls
from tests.integration.test_lifecycle import version_4_archive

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
        load = dict(camera="F3", loaded_at="2025-06-02")
        no_folder = "Enter the full path of an existing scan folder."
        no_archive = "Choose a single roll folder, not an archive."
        new_film = "“New film” is a new film. Give its ISO and format."
        date = "Use the YYYY-MM-DD date format."
        here, missing = str(self.archive), str(self.archive / "missing")
        for path, data, detail in (
            ("cameras", dict(name=" "), "cameras is required."),
            ("cameras", dict(name="F3", new=True), "F3 already exists."),
            ("cameras", dict(name="F3", with_camera="F3"), "Choose another camera."),
            ("lenses", dict(name=" "), "name is required."),
            (
                "adapters",
                dict(lens_mount="M42", camera_mount="M42"),
                "An adapter needs two different mounts.",
            ),
            (
                "equipment/delete",
                dict(kind="cameras", name="F3"),
                "F3 cannot be deleted. Rolls that use it: 1.",
            ),
            (
                "equipment/delete",
                dict(kind="lenses", name="Missing"),
                "Value not found: Missing",
            ),
            ("stock", film | dict(quantity=0), "Quantity must be positive."),
            (
                "stock",
                film | dict(film="A · B", quantity=1),
                "A film name cannot contain “·”.",
            ),
            ("stock", dict(film="New film", quantity=1), new_film),
            ("rolls", film | load | dict(loaded_at="tomorrow"), date),
            (f"rolls/{roll}", dict(loaded_at="tomorrow"), date),
            (f"rolls/{roll}", dict(film="New film"), new_film),
            (
                f"rolls/{roll}/status",
                dict(status="archived", expected="loaded"),
                "Cannot change status from loaded to archived.",
            ),
            (f"rolls/{roll}/scans", dict(path=missing), no_folder),
            (f"rolls/{roll}/scans", dict(path=here), no_archive),
            ("preview", dict(path=missing), no_folder),
            ("preview", dict(path=here), no_archive),
        ):
            with self.subTest(path=path, data=data):
                self.assertEqual(
                    self.refusal(url + "api/" + path, data),
                    (400, {"detail": detail, "reason": "validation"}),
                )
        for path, data, status, detail in (
            (
                f"rolls/{roll}/status",
                dict(status="processing", expected="failed"),
                409,
                "This roll changed meanwhile: it is loaded now. Check and try again.",
            ),
            (
                "rolls/missing/status",
                dict(status="failed", expected="loaded"),
                404,
                "Roll not found.",
            ),
            (
                "stock/999/load",
                load,
                409,
                "This stock position is used up. Choose a film again.",
            ),
        ):
            with self.subTest(path=path, data=data):
                self.assertEqual(
                    self.refusal(url + "api/" + path, data),
                    (status, {"detail": detail, "reason": "conflict"}),
                )

    def refusal(self, url, data):
        headers = {"Content-Type": "application/json", "X-Roll": "1"}
        headers["Origin"] = url.partition("/api/")[0]
        request = Request(url, json.dumps(data).encode(), headers)
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=10)
        with caught.exception as answer:
            return answer.code, json.load(answer)

    def test_rl_serve_is_english_from_its_start(self):
        self.age(db.LATEST + 1)
        with closing(accounts.create(self.archive)) as conn:
            conn.execute(
                "INSERT INTO users (id, name, created_at) VALUES ('u', 'Ann', 't')"
            )
        folder = self.archive / "users/u"
        folder.mkdir(parents=True)
        (self.archive / ".roll").rename(folder / ".roll")
        self.env |= {
            "ROLL_SECRET": "test-secret-" * 4,
            "ROLL_TELEGRAM_CLIENT_ID": "1",
            "ROLL_TELEGRAM_CLIENT_SECRET": "client-secret",
        }
        public = ("--public-url", "https://roll.example.test")
        refusal = json.loads(self.rl("serve", "--archive", str(self.archive), *public))
        self.assertIn("version", refusal["reason"])
        self.assertNotRegex(refusal["reason"], RUSSIAN)

    def age(self, version):
        with closing(sqlite3.connect(db.db_path(self.archive))) as conn:
            conn.execute(f"PRAGMA user_version = {version}")

    def test_the_cli_tells_once_about_an_upgrade_in_its_language(self):
        config = Path(self.env["HOME"]) / ".config/roll/config.toml"
        russian = config.read_text()
        for language, text in (
            ("RU", "База архива обновлена с версии {} до {}. Копия до обновления: "),
            ("EN", "Archive database upgraded from version {} to {}. Copy before the "
                   "upgrade: "),
        ):  # fmt: skip
            with self.subTest(language):
                shutil.rmtree(self.archive / ".roll")
                config.write_text(russian.replace("RU", language))
                version_4_archive(self.archive)
                done = subprocess.run(
                    [*RL, "status"], env=self.env, text=True, capture_output=True
                )
                (copy,) = (self.archive / ".roll/backups").iterdir()
                notice = text.format(4, db.LATEST) + str(copy)
                self.assertEqual(done.stderr.splitlines()[0], notice)
                self.assertEqual((done.stdout + done.stderr).count(str(copy)), 1)


if __name__ == "__main__":
    unittest.main()
