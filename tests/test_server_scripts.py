import os
import re
import shutil
import signal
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
        shutil.copy(ROOT / "scripts/revoke-sessions.sh", self.site / "scripts")
        self.data.mkdir()
        with closing(accounts.create(self.data)) as conn:
            conn.execute(
                "INSERT INTO users (id, name, created_at) VALUES ('u', 'Ann', '2025')"
            )
            conn.execute(
                "INSERT INTO sessions (digest, user_id, created_at, last_seen_at) "
                "VALUES ('d', 'u', '2025', '2025')"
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

    def sessions(self):
        with closing(sqlite3.connect(self.data / "auth.db")) as conn:
            return conn.execute("SELECT count(*) FROM sessions").fetchone()[0]

    def test_revoking_sessions_can_be_repeated_and_needs_no_table(self):
        script = str(ROOT / "scripts/revoke-sessions.sh")
        for ended in (1, 0):
            done = self.run_in(script, str(self.data / "auth.db"))
            self.assertEqual(done.stdout, f"Sessions ended: {ended}\n", done.stderr)
        self.assertEqual((self.sessions(), self.name()), (0, "Later"))
        with closing(sqlite3.connect(self.data / "auth.db")) as conn:
            conn.execute("DROP TABLE sessions")
        done = self.run_in(script, str(self.data / "auth.db"))
        self.assertEqual(done.stdout, "Sessions ended: 0\n", done.stderr)

        damaged = self.root / "damaged.db"
        damaged.write_bytes(b"no database" * 99)
        for path in (self.root / "missing.db", damaged):
            done = self.run_in(script, str(path))
            self.assertNotEqual(done.returncode, 0)
            self.assertNotIn("Sessions ended", done.stdout)
        self.assertFalse((self.root / "missing.db").exists())

    def test_sqlite_settings_of_the_operator_do_not_keep_sessions(self):
        (self.root / "sqlite3").mkdir()
        (self.root / "sqlite3/sqliterc").write_text(".headers on\n")
        script = str(ROOT / "scripts/revoke-sessions.sh")
        done = self.run_in(
            script, str(self.data / "auth.db"), XDG_CONFIG_HOME=str(self.root)
        )
        self.assertEqual(done.stdout, "Sessions ended: 1\n", done.stderr)
        self.assertEqual(self.sessions(), 0)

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
        self.assertEqual((self.name(), self.sessions()), ("Ann", 0))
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

    def git(self, *args):
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.test")
        command = ("git", "-C", str(self.site), *identity, *args)
        return subprocess.run(
            command, check=True, text=True, capture_output=True
        ).stdout.strip()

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
        self.assertEqual((self.name(), self.sessions()), ("Ann", 0))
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

    def test_a_restore_that_cannot_end_the_sessions_touches_nothing(self):
        self.snapshot(self.root / "snapshot")
        shutil.copy(ROOT / "scripts/restore.sh", self.site / "scripts")
        self.program("site/scripts/revoke-sessions.sh", "exit 1")
        self.calls.write_text("")
        done = self.run_in(
            str(self.site / "scripts/restore.sh"),
            str(self.root / "snapshot"),
            ROLL_DATA=str(self.data),
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.calls.read_text(), "")  # the container still runs
        self.assertEqual(self.name(), "Later")
        self.assertEqual([*self.root.glob("data.*")], [])

    def test_a_restore_works_without_the_data_folder(self):
        self.snapshot(self.root / "snapshot")
        shutil.copy(ROOT / "scripts/restore.sh", self.site / "scripts")
        self.program("site/scripts/compose.sh", 'docker compose "$1"')
        shutil.rmtree(self.data)
        done = self.run_in(
            str(self.site / "scripts/restore.sh"),
            str(self.root / "snapshot"),
            ROLL_DATA=f"{self.data}/",
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.name(), self.sessions()), ("Ann", 0))
        self.assertEqual([*self.root.glob("data.*")], [])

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

        git = self.git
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
            'docker compose "$1"; [ "$1" = up ] || exit 0\n'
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

    def deploy(self, *healthy, **env):
        """The real deploy.sh, which finds v1.1.0 and then v1.0.0 healthy or not."""
        self.flags = self.root / "flags"
        self.seen = self.root / "seen"
        shutil.copy(ROOT / "scripts/deploy.sh", self.site / "scripts")
        self.program(
            "site/scripts/backup.sh",
            'echo backup >> "$CALLS"; echo snapshot\n'
            '[ "$BROKEN" != connection ] || kill -HUP $PPID; [ "$BROKEN" != backup ]',
        )
        self.program(
            "site/scripts/compose.sh",
            'docker compose "$1" && [ "$BROKEN" != secrets ]',
        )
        # Each healthcheck writes down the flags it finds and takes the next answer.
        self.program(
            "site/scripts/healthcheck.sh",
            'ls "$HUB_MAINTENANCE" 2>/dev/null | tr "\\n" " " >> "$SEEN"; echo >> "$SEEN"\n'
            'answer=$(head -n 1 "$ANSWERS"); sed 1d "$ANSWERS" > "$ANSWERS.new"\n'
            'mv "$ANSWERS.new" "$ANSWERS"; $answer',
        )
        self.program(
            "bin/docker",
            'echo "$2" >> "$CALLS"; [ "$2" != build ] || ls "$HUB_MAINTENANCE" >> "$BUILD" 2>&1\n'
            '[ "$2" != "$BROKEN" ]',
        )
        (self.root / "answers").write_text("\n".join(healthy) + "\n")
        self.seen.write_text("")
        self.git("init", "-q")
        self.git("remote", "add", "origin", str(self.site))
        self.git("add", ".")
        self.git("commit", "-qm", "working")
        self.git("tag", "v1.0.0")
        self.git("commit", "-q", "--allow-empty", "-m", "new")
        self.git("tag", "v1.1.0")
        working = self.git("rev-parse", "--short=12", "v1.0.0")
        (self.site / ".roll-current").write_text(working + "\n")
        return self.run_in(
            str(self.site / "scripts/deploy.sh"),
            "v1.1.0",
            **{
                "ROLL_DATA": str(self.data),
                "HUB_MAINTENANCE": str(self.flags),
                "SEEN": str(self.seen),
                "ANSWERS": str(self.root / "answers"),
                "BUILD": str(self.root / "build"),
                **env,
            },
        )

    def assert_planned_for_a_quarter_of_an_hour(self, line):
        slots = [int(name.removeprefix("roll.")) for name in line.split()]
        now = int(time.time()) // 100
        self.assertLessEqual(slots[0], now)
        self.assertGreaterEqual(slots[0], now - 1)
        self.assertEqual(slots, list(range(slots[0], slots[0] + 10)))

    def test_a_restart_is_planned_until_the_deployment_ends(self):
        cases = {
            "deployed": (["true"], 0, "deployed: OK"),
            "rolled back": (["false", "true"], 1, "Rolled back to"),
            "both failed": (["false", "false"], 1, "did not start again either"),
        }
        for name, (healthy, code, text) in cases.items():
            with self.subTest(name):
                self.setUp()
                (self.root / "flags").mkdir()
                # Left by a killed deployment.
                (self.root / "flags/roll.1").touch()
                done = self.deploy(*healthy)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertIn(text, done.stdout + done.stderr)
                self.assertNotIn("::warning::", done.stdout)
                seen = self.seen.read_text().splitlines()
                self.assertEqual(len(seen), len(healthy))
                for line in seen:
                    self.assert_planned_for_a_quarter_of_an_hour(
                        line.removeprefix("roll.1 ")
                    )
                self.assertEqual(list(self.flags.iterdir()), [])

    def test_the_old_version_still_works_during_the_build(self):
        (self.root / "flags").mkdir()
        (self.root / "flags/roll.2").touch()  # of another deployment
        done = self.deploy("true", BROKEN="build")
        self.assertEqual(done.returncode, 1)
        self.assertIn("The running version was not changed", done.stderr)
        self.assertEqual(set((self.root / "build").read_text().split()), {"roll.2"})
        self.assertTrue((self.flags / "roll.2").exists())
        self.assertEqual(self.seen.read_text(), "")

    def test_nothing_is_written_after_the_snapshot(self):
        before = "config build config stop backup"
        cases = {
            "deployed": (["true"], "", 0, f"{before} up ps"),
            "rolled back": (
                ["false", "true"],
                "",
                1,
                f"{before} up stop config build up",
            ),
            "no snapshot": ([], "backup", 1, f"{before} start"),
            "connection lost": ([], "connection", -signal.SIGHUP, f"{before} start"),
            "no stop": ([], "stop", 1, "config build config stop start"),
            "no secrets": ([], "secrets", 1, "config build config"),
            "no build": ([], "build", 1, "config build"),
        }
        for name, (healthy, broken, code, calls) in cases.items():
            with self.subTest(name):
                self.setUp()
                done = self.deploy(*healthy, BROKEN=broken)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(self.calls.read_text().split(), calls.split())

    def test_a_deployment_goes_on_without_the_maintenance_page(self):
        for name, healthy, code in (
            ("no folder", ["true"], 0),
            ("no right to write", ["true"], 0),
            ("no folder, rolled back", ["false", "true"], 1),
        ):
            with self.subTest(name):
                self.setUp()
                if name == "no right to write":
                    (self.root / "flags").mkdir(mode=0o500)
                done = self.deploy(*healthy)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(done.stdout.count("::warning::"), len(healthy))
                self.assertNotIn(str(self.flags), done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
