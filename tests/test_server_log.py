import http.client
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from tests.support import PUBLIC

# The real rl serve; /health then fails once with a handled error and once with an unhandled one.
SERVE = """
import sys
from pathlib import Path
from unittest.mock import patch
from roll.web import server

errors = [OSError("disk failed"), RuntimeError("unexpected failure")]
with patch.object(server.accounts, "connect", side_effect=errors):
    server.serve_remote(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
"""


class ServerLogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "log"
        data = Path(tmp.name) / "data"
        data.mkdir()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        env = {
            "HOME": tmp.name,
            "ROLL_SECRET": "test-secret-" * 4,
            "ROLL_TELEGRAM_CLIENT_ID": "123",
            "ROLL_TELEGRAM_CLIENT_SECRET": "client-secret",
        }
        with self.log.open("w") as log:
            self.server = subprocess.Popen(
                [sys.executable, "-c", SERVE, str(data), str(self.port), PUBLIC],
                cwd=Path(__file__).parents[1],
                env=env,
                stdout=log,
                stderr=log,
            )
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 20
        while "Uvicorn running" not in self.log.read_text():
            if self.server.poll() is not None or time.monotonic() > deadline:
                self.fail(f"rl serve did not start:\n{self.log.read_text()}")
            time.sleep(0.05)

    def stop(self):
        self.server.terminate()
        try:
            self.server.wait(10)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.wait()

    def get(self, path):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", path, headers={"Host": urlsplit(PUBLIC).netloc})
        return connection.getresponse().status

    def test_addresses_stay_out_of_the_log_and_errors_stay_in(self):
        for path, status in (
            ("/invite/PRIVATE-invitation", 303),
            ("/login?message=invited&invite=PRIVATE-invitation", 200),
            ("/auth/telegram?invite=PRIVATE-invitation", 303),
            ("/auth/telegram/callback?state=PRIVATE-state&code=PRIVATE-code", 303),
            ("/health", 400),
            ("/health", 500),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path), status)
        self.stop()
        log = self.log.read_text()
        self.assertNotIn("PRIVATE", log)
        for line in (
            "GET /health failed",
            "OSError: disk failed",
            "Exception in ASGI application",
            "RuntimeError: unexpected failure",
        ):
            self.assertIn(line, log)


if __name__ == "__main__":
    unittest.main()
