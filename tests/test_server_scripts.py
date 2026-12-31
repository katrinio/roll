import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

import tests  # noqa: F401 - a temporary HOME, before Roll reads it
from roll.app.workspace import accounts, archive_db

ROOT = Path(__file__).parents[1]
SHELLS = [shell for shell in ("bash", "zsh") if shutil.which(shell)]


@unittest.skipUnless(SHELLS and shutil.which("sqlite3"), "needs a shell and sqlite3")
class ServerScriptTests(unittest.TestCase):
    """What an operator runs on the server, with a stand-in for docker."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data, self.site = self.root / "data", self.root / "site"
        self.calls = self.root / "calls"
        self.program("bin/docker", 'echo "$2" >> "$CALLS"; [ "$2" != "$BROKEN" ]')
        self.program("site/scripts/healthcheck.sh", "true")
        self.data.mkdir()
        with closing(accounts.create(self.data)) as conn:
            conn.execute(
                "INSERT INTO users (id, name, created_at) VALUES ('u', 'Ann', '2025')"
            )
        (self.data / "backups").mkdir()
        self.copy = self.data / "backups/auth-20250101-v1.db"
        shutil.copy(self.data / "auth.db", self.copy)
        with closing(sqlite3.connect(self.data / "auth.db")) as conn, conn:
            conn.execute("UPDATE users SET name = 'Later'")

    def program(self, name, code):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{code}\n")
        path.chmod(0o755)

    def run_in(self, *command, **env):
        env = {"CALLS": str(self.calls), "BROKEN": "", **env}
        env["PATH"] = f"{self.root / 'bin'}:{os.environ['PATH']}"
        return subprocess.run(command, env=env, text=True, capture_output=True)

    def restore(self, shell, copy=None, **env):
        """The steps of docs/deployment.md as they are written there."""
        text = (ROOT / "docs/deployment.md").read_text(encoding="utf-8")
        steps = re.search(r"### Only the accounts.*?```sh\n(.*?)```", text, re.S)[1]
        steps = steps.replace("/srv/data/roll", str(self.data))
        steps = steps.replace("/home/katrin/projects/roll", str(self.site))
        if copy:
            steps = steps.replace("auth-TIME-vOLD.db", copy)
        self.calls.write_text("")
        return self.run_in(shell, "-c", steps, **env)

    def name(self):
        with closing(sqlite3.connect(self.data / "auth.db")) as conn:
            return conn.execute("SELECT name FROM users").fetchone()[0]

    def test_a_mistake_or_a_bad_copy_touches_nothing(self):
        backups = self.data / "backups"
        (backups / "empty.db").touch()
        (backups / "damaged.db").write_bytes(b"no database" * 99)
        archive_db.create_archive(self.root)
        shutil.copy(self.root / ".roll/roll.db", backups / "catalog.db")
        for shell in SHELLS:
            for copy in (None, "missing.db", "empty.db", "damaged.db", "catalog.db"):
                with self.subTest(shell=shell, copy=copy):
                    done = self.restore(shell, copy)
                    self.assertNotEqual(done.returncode, 0)
                    self.assertNotIn("Restored", done.stdout)
                    self.assertEqual(self.calls.read_text(), "")
                    self.assertEqual(self.name(), "Later")

    def test_a_container_that_does_not_stop_keeps_its_accounts(self):
        for shell in SHELLS:
            with self.subTest(shell):
                done = self.restore(shell, self.copy.name, BROKEN="stop")
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.calls.read_text(), "stop\n")
                self.assertEqual(self.name(), "Later")
                (aside,) = self.data.glob("auth-before-restore-*")
                aside.rmdir()  # empty; the next shell may need the same name

    def test_the_copy_comes_back_and_the_rest_is_kept_aside(self):
        journal = self.data / "auth.db-journal"
        journal.write_text("left by a crash")
        done = self.restore(SHELLS[0], self.copy.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.endswith("Restored\n"))
        self.assertEqual(self.calls.read_text(), "stop\nstart\n")
        self.assertEqual(self.name(), "Ann")
        self.assertFalse(journal.exists())
        (aside,) = self.data.glob("auth-before-restore-*")
        self.assertEqual(
            {path.name for path in aside.iterdir()}, {"auth.db", "auth.db-journal"}
        )

    def test_the_log_of_a_failed_version_stays_on_the_server(self):
        shutil.copy(ROOT / "scripts/healthcheck.sh", self.site / "scripts")
        self.program("bin/docker", 'echo "PRIVATE $2"')
        self.program("bin/curl", "exit 1")
        self.program("bin/sleep", "true")
        self.addCleanup(os.umask, os.umask(0))
        done = self.run_in(
            str(self.site / "scripts/healthcheck.sh"), ROLL_TAG="abc", COLUMNS="80"
        )
        self.assertEqual(done.returncode, 1)
        folder = self.site / ".roll-failed"
        (log,) = folder.iterdir()
        self.assertRegex(log.name, r"^\d{8}T\d{6}Z-abc\.log$")
        self.assertEqual(log.read_text(), "PRIVATE logs\n")
        self.assertNotIn("PRIVATE logs", done.stdout + done.stderr)
        self.assertTrue(done.stdout.endswith(f"/.roll-failed/{log.name}\n"))
        for path, mode in ((folder, 0o700), (log, 0o600)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

        # A folder and a log that were already there, open to everyone.
        old = folder / "20260101T000000Z-old.log"
        old.touch()
        old.chmod(0o644)
        folder.chmod(0o755)
        self.run_in(str(self.site / "scripts/healthcheck.sh"), ROLL_TAG="next")
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        logs = {
            log.name[17:]: stat.S_IMODE(log.stat().st_mode) for log in folder.iterdir()
        }
        self.assertEqual(logs, dict.fromkeys(("abc.log", "next.log", "old.log"), 0o600))

    def test_the_daily_snapshot_deletes_logs_after_two_weeks(self):
        shutil.copy(ROOT / "scripts/backup.sh", self.site / "scripts")
        folder = self.site / ".roll-failed"
        folder.mkdir()
        for days in (13, 14, 15):
            log = folder / f"{days}.log"
            log.touch()
            made = time.time() - days * 86400 - 60
            os.utime(log, (made, made))
        done = self.run_in(
            str(self.site / "scripts/backup.sh"),
            ROLL_DATA=str(self.data),
            ROLL_BACKUPS=str(self.root / "snapshots"),
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([path.name for path in folder.iterdir()], ["13.log"])

    def test_only_the_owner_can_read_a_snapshot(self):
        self.addCleanup(os.umask, os.umask(0o022))
        done = self.run_in(
            str(ROOT / "scripts/backup.sh"),
            ROLL_DATA=str(self.data),
            ROLL_BACKUPS=str(self.root / "snapshots"),
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        snapshot = Path(done.stdout.strip())
        for path, mode in ((snapshot, 0o700), (snapshot / "auth.db", 0o600)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def snapshot(self, folder):
        """An older snapshot and data as they are on the server: open to everyone."""
        user = folder / "users/u"
        (user / "sheets").mkdir(parents=True)
        shutil.copy(self.copy, folder / "auth.db")
        archive_db.create_archive(user)
        (user / ".roll/roll.db").rename(user / "roll.db")
        shutil.rmtree(user / ".roll")
        (user / "sheets/a.jpg").write_text("sheet")
        for top in (folder, self.data):
            for path in (top, *top.rglob("*")):
                path.chmod(0o755 if path.is_dir() else 0o644)
        (user / "sheets/a.jpg").chmod(0o600)  # Roll writes its sheets closed

    def assert_restored_for_the_owner_only(self):
        self.assertEqual(self.name(), "Ann")
        paths = {p.relative_to(self.data).as_posix() for p in self.data.rglob("*")}
        self.assertLessEqual(
            {"auth.db", "users/u/.roll/roll.db", "users/u/.roll/sheets/a.jpg"}, paths
        )
        for path in (self.data, *self.data.rglob("*")):
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o700 if path.is_dir() else 0o600, path)
        (aside,) = self.root.glob("data.before-restore-*")
        self.assertTrue((aside / "auth.db").exists())
        self.assertEqual(stat.S_IMODE(aside.stat().st_mode), 0o700)

    def test_only_the_owner_can_read_restored_and_replaced_data(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.snapshot(self.root / "snapshot")
        shutil.copy(ROOT / "scripts/restore.sh", self.site / "scripts")
        self.program("site/scripts/compose.sh", 'docker compose "$1"')
        done = self.run_in(
            str(self.site / "scripts/restore.sh"),
            str(self.root / "snapshot"),
            ROLL_DATA=str(self.data),
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls.read_text(), "stop\nup\n")
        self.assert_restored_for_the_owner_only()

    def test_an_automatic_rollback_restores_for_the_owner_only(self):
        """The real deploy.sh: the new version changes the schema and does not start."""
        self.addCleanup(os.umask, os.umask(0o022))
        self.snapshot(self.root / "older")  # opens the data
        (self.data / "auth.db").unlink()
        shutil.copy(self.copy, self.data / "auth.db")
        catalog = self.data / "users/u"
        archive_db.create_archive(catalog)
        (catalog / ".roll/sheets").mkdir()
        shutil.copy(self.root / "older/users/u/sheets/a.jpg", catalog / ".roll/sheets")

        def git(*args):
            identity = ("-c", "user.name=t", "-c", "user.email=t@example.test")
            command = ("git", "-C", str(self.site), *identity, *args)
            return subprocess.run(
                command, check=True, text=True, capture_output=True
            ).stdout.strip()

        for name in ("deploy.sh", "backup.sh", "restore.sh"):
            shutil.copy(ROOT / "scripts" / name, self.site / "scripts")
        self.program("site/scripts/compose.sh", 'docker compose "$1"')
        git("init", "-q")
        git("remote", "add", "origin", str(self.site))
        git("add", ".")
        git("commit", "-qm", "working")
        git("tag", "v1.0.0")
        working = git("rev-parse", "--short=12", "HEAD")
        self.program("site/scripts/healthcheck.sh", "false")
        self.program(
            "site/scripts/compose.sh",
            'docker compose "$1"\n'
            'sqlite3 "$ROLL_DATA/auth.db" "PRAGMA user_version = 99; '
            "UPDATE users SET name = 'Migrated'\"",
        )
        git("commit", "-qam", "broken")
        git("tag", "v1.1.0")
        (self.site / ".roll-current").write_text(working + "\n")

        done = self.run_in(
            str(self.site / "scripts/deploy.sh"),
            "v1.1.0",
            ROLL_DATA=str(self.data),
            ROLL_BACKUPS=str(self.root / "snapshots"),
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"Rolled back to {working} with the snapshot", done.stderr)
        self.assertEqual(git("rev-parse", "--short=12", "HEAD"), working)
        self.assert_restored_for_the_owner_only()


if __name__ == "__main__":
    unittest.main()
