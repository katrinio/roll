import base64
import http.client
import io
import json
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from hub_kit.auth import sessions
from PIL import Image

from roll.app.workspace import accounts, db, server_catalog
from roll.web import auth
from tests.support import PUBLIC, ROOT, server_settings
from tests.integration.test_lifecycle import version_4_archive

RL = "from roll.cli import app; app()"
# /health then fails once with a handled error and once with an unhandled one.
BROKEN = """
from unittest.mock import patch
from roll.web import server

errors = [OSError("disk failed"), RuntimeError("unexpected failure")]
with patch.object(server.accounts, "connect", side_effect=errors):
    from roll.cli import app; app()
"""
SECRETS = {
    "ROLL_TELEGRAM_CLIENT_ID": "123",
    "ROLL_TELEGRAM_CLIENT_SECRET": "client-secret",
    "ROLL_ADMIN_TOKEN": "admin-token-value",
    "ROLL_POSTHOG_KEY": "phc_project_key",
}
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


class ServerLogTests(unittest.TestCase):
    """The real command rl serve and every line it writes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.data = self.home / "data"
        self.data.mkdir()
        self.server = None
        self.addCleanup(self.stop)

    def launch(self, code=RL, **env):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        command = [sys.executable, "-c", code, "serve", "--archive", str(self.data)]
        command += ["--public-url", PUBLIC, "--port", str(self.port)]
        with (self.home / "out").open("w") as out, (self.home / "err").open("w") as err:
            self.server = subprocess.Popen(
                command,
                cwd=ROOT,
                env={"HOME": str(self.home), **SECRETS, **env},
                stdout=out,
                stderr=err,
            )

    def start(self, code=RL, **env):
        self.launch(code, **env)
        deadline = time.monotonic() + 20
        while "Uvicorn running" not in (self.home / "out").read_text():
            if self.server.poll() is not None or time.monotonic() > deadline:
                self.fail(f"rl serve did not start:\n{self.records()}")
            time.sleep(0.05)

    def stop(self):
        if self.server is None:
            return
        self.server.terminate()
        try:
            self.server.wait(10)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.wait()

    def records(self):
        """Every line is a JSON record of roll, and nothing goes to stderr."""
        self.assertEqual((self.home / "err").read_text(), "")
        lines = (self.home / "out").read_text().splitlines()
        records = [json.loads(line) for line in lines]
        for record in records:
            self.assertEqual(record["service"], "roll")
            self.assertTrue(record["version"])
        return records

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        headers = {"Host": urlsplit(PUBLIC).netloc, **headers}
        if body is not None:
            body = json.dumps(body)
            headers |= {"Origin": PUBLIC, "X-Roll": "1"}
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body, headers)
        answer = connection.getresponse()
        return answer.status, answer.getheader("X-Request-ID"), answer.read()

    def named(self, message):
        return [r for r in self.records() if r["message"].strip() == message]

    def test_a_request_leaves_its_route_and_never_its_address(self):
        self.start()
        callback = "/auth/telegram/callback"
        cases = (
            ("/invite/PRIVATE-invitation", 303, "/invite/{code}"),
            ("/login?message=invited&invite=PRIVATE-invitation", 200, "/login"),
            ("/auth/telegram?invite=PRIVATE-invitation", 303, "/auth/telegram"),
            (f"{callback}?state=PRIVATE-state&code=PRIVATE-code", 303, callback),
            ("/PRIVATE-path?q=PRIVATE", 401, "<unmatched>"),
        )
        ids = []
        for path, status, _ in cases:
            answer = self.request(
                "GET", path, Cookie="__Host-roll_login=PRIVATE-cookie"
            )
            self.assertEqual(answer[0], status)
            ids.append(answer[1])
        self.assertEqual(self.request("GET", "/health")[0], 200)  # not in the log
        self.stop()
        self.assertEqual(
            [
                (r["route"], r["status"], r["request_id"])
                for r in self.named("Request finished")
            ],
            [(route, status, i) for (_, status, route), i in zip(cases, ids)],
        )
        (refused,) = self.named("Telegram sign-in failed")
        self.assertEqual((refused["reason"], refused["request_id"]), ("state", ids[3]))
        self.assertNotIn("PRIVATE", (self.home / "out").read_text())

    def test_an_error_is_written_once_and_belongs_to_its_request(self):
        self.start(BROKEN)
        for status, message, error in (
            (400, "Request failed", "OSError: disk failed"),
            (500, "Exception in ASGI application", "RuntimeError: unexpected failure"),
        ):
            with self.subTest(status=status):
                code, request_id, _ = self.request("GET", "/health")
                self.assertEqual(code, status)
                deadline = time.monotonic() + 5  # uvicorn writes after the answer
                while not self.named(message) and time.monotonic() < deadline:
                    time.sleep(0.05)
                (record,) = self.named(message)
                self.assertEqual(record["level"], "ERROR")
                self.assertEqual(record["request_id"], request_id)
                self.assertIn(error, record["stack"])
        self.stop()
        self.assertEqual(sum("stack" in record for record in self.records()), 2)

    def test_nothing_about_a_user_reaches_the_log(self):
        with closing(accounts.create(self.data)) as conn:
            user = accounts.sign_in(
                conn,
                telegram_sub="PRIVATE-sub",
                telegram_id=987654321,
                name="PRIVATE-name",
                username="PRIVATE-username",
                limit=5,
                daily_limit=3,
                owner=True,
            )
        session = auth.start_session(self.data, user.id)
        cookie = f"{server_settings().session_cookie}={session}"
        image = io.BytesIO()
        Image.new("RGB", (60, 40), "red").save(image, "JPEG")
        sheet = {"image": base64.b64encode(image.getvalue()).decode()}
        film = dict(film="PRIVATE-film", film_iso=918273645, film_format="120")
        roll = dict(camera="PRIVATE-camera", loaded_at="2019-08-07", name="PRIVATE-dir")

        self.start(LOG_LEVEL="DEBUG")

        def post(path, **body):
            return self.request("POST", f"/api/{path}", body, Cookie=cookie)

        made = post("import", **film, **roll, **sheet, tags="PRIVATE-tag")
        self.assertEqual(made[0], 200, made[2])
        roll_id = json.loads(made[2])["id"]
        self.assertEqual(post(f"rolls/{roll_id}/sheet", **sheet)[0], 200)
        self.assertEqual(post("stock", **film, quantity=0)[0], 400)
        self.assertEqual(post("stock", film=["PRIVATE"])[0], 422)
        self.assertEqual(
            post(f"rolls/{roll_id}", comment="PRIVATE-note", name="PRIVATE")[0], 200
        )
        code = json.loads(
            self.request(
                "POST",
                "/admin-api/invitations",
                {},
                Authorization=f"Bearer {SECRETS['ROLL_ADMIN_TOKEN']}",
            )[2]
        )["url"].rpartition("/")[2]
        self.assertEqual(self.request("GET", f"/invite/{code}")[0], 303)
        # A failure whose text names a path inside the folder of the user.
        sheets = server_catalog.folder(self.data / "users" / user.id)
        sheets.rename(sheets.with_name("moved"))
        sheets.touch()
        self.assertEqual(post(f"rolls/{roll_id}/sheet", **sheet)[0], 400)
        answer = self.request("POST", "/logout", {}, Cookie=cookie)
        self.assertEqual((answer[0], post("stock", **film)[0]), (303, 401))
        self.stop()

        (ended,) = self.named("Session ended")
        self.assertEqual((ended["session_id"], ended["reason"]), (1, "logout"))

        (imported,) = self.named("Roll imported")
        (saved,) = self.named("Contact sheet saved")
        self.assertEqual((imported["roll_id"], saved["roll_id"]), (roll_id, roll_id))
        (failed,) = self.named("Request failed")
        self.assertIn("FileExistsError", failed["stack"])
        self.assertIn("/users/<user>/.roll/sheets", failed["stack"])
        text = (self.home / "out").read_text()
        for value in (
            "PRIVATE", "987654321", "918273645", "2019-08-07", user.id, session, sessions.digest(session), code,
            sheet["image"][:40], *(v for k, v in SECRETS.items() if k[-2:] != "ID"),
        ):  # fmt: skip
            with self.subTest(value=value[:12]):
                self.assertNotIn(value, text)
        self.assertEqual(set(re.findall(UUID, text)), {roll_id})

    def test_an_upgrade_and_repaired_sheets_are_written_once(self):
        with closing(sqlite3.connect(self.data / "auth.db")) as conn:
            conn.executescript(
                db.migrations(accounts.SCHEMA)[0][1] + "PRAGMA user_version = 1;"
                "INSERT INTO users (id, telegram_id, name, created_at, approved_at) "
                "VALUES ('0cebfef3-fc74-4fc6-b10e-a810f54b30a0', 5, 'Ann', 't', 't');"
            )
        root = self.data / "users/0cebfef3-fc74-4fc6-b10e-a810f54b30a0"
        known = next(iter(version_4_archive(root)))
        unknown = "00000000-0000-4000-8000-999999999999"
        for roll_id in (known, unknown):
            path = server_catalog.sheet_file(root, roll_id)
            path.with_suffix(server_catalog.PENDING).touch()
        self.start()
        self.stop()
        copies = {
            "accounts": r"/data/backups/auth-\S+-v1\.db",
            "catalog": r"/data/users/<user>/\.roll/backups/roll-\S+-v4\.db",
        }
        upgrades = self.named("Database upgraded")
        self.assertEqual([r["database"] for r in upgrades], ["accounts", "catalog"])
        for record in upgrades:
            self.assertRegex(record["copy"], copies[record["database"]] + "$")
        self.assertEqual(
            [(r["old"], r["new"]) for r in upgrades],
            [(1, accounts.LATEST), (4, db.LATEST)],
        )
        for result, roll_id in (("finished", known), ("removed", unknown)):
            (record,) = self.named(f"Interrupted contact sheet {result}")
            self.assertEqual(record["roll_id"], roll_id)

    def test_a_refused_start_is_one_critical_record_without_the_value(self):
        def damage():
            (self.data / "auth.db").write_bytes(b"no database" * 99)

        for message, detail, env, prepare in (
            (
                "Server cannot start",
                "Set ROLL_TELEGRAM_CLIENT_ID",
                {"ROLL_TELEGRAM_CLIENT_ID": ""},
                None,
            ),
            (
                "Server cannot start",
                "ROLL_OWNER_TELEGRAM_ID takes a number.",
                {"ROLL_OWNER_TELEGRAM_ID": "PRIVATE"},
                None,
            ),
            ("Uncaught exception", "file is not a database", {}, damage),
        ):
            with self.subTest(detail):
                if prepare:
                    prepare()
                self.launch(**env)
                self.assertEqual(self.server.wait(20), 1)
                (record,) = self.records()
                self.assertEqual(
                    (record["level"], record["message"]), ("CRITICAL", message)
                )
                self.assertIn(detail, record.get("reason") or record["stack"])
                self.assertNotIn("PRIVATE", json.dumps(record))


if __name__ == "__main__":
    unittest.main()
