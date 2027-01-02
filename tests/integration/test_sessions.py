import sqlite3
import subprocess
import sys
import threading
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt

from roll.app.workspace import accounts, db
from roll.web import auth
from tests.integration.test_auth import ServerAuthCase
from tests.support import PUBLIC, server_settings
from tests.unit.test_accounts import AccountsCase

COOKIE = "__Host-roll_session"
NOW = datetime(2027, 1, 1, tzinfo=UTC)


class SessionCase(ServerAuthCase):
    def setUp(self):
        super().setUp()
        self.client = self.start()
        self.mode("open")

    def signed_in(self, client=None, **identity):
        """Sign in through Telegram and return the token that the browser got."""
        client = client or self.client
        answer = self.telegram_login(client, **identity)
        self.assertEqual(answer.headers["location"], "/")
        return client.cookies[COOKIE]

    def status(self, token, name=COOKIE):
        """What a browser with only this cookie gets."""
        with self.browser() as client:
            headers = {"Cookie": f"{name}={token}"}
            return client.get("/api/rolls", headers=headers).status_code

    def browser(self):
        client = self.start()
        client._transport.raise_server_exceptions = False
        return client

    def logout(self, client=None, **headers):
        return (client or self.client).post(
            "/logout", headers={"Origin": PUBLIC, **headers}
        )

    def sql(self, statement, *values):
        with closing(accounts.connect(self.data)) as conn:
            return conn.execute(statement, values).fetchall()

    def age(self, created, seen):
        now = datetime.now(UTC)
        self.sql(
            "UPDATE sessions SET created_at = ?, last_seen_at = ?",
            accounts._iso(now - created),
            accounts._iso(now - seen),
        )

    def act(self, action, telegram_id=42):
        with closing(accounts.connect(self.data)) as conn:
            (user,) = [u for u in accounts.users(conn) if u.telegram_id == telegram_id]
            return action(conn, user.id)


class SessionTests(SessionCase):
    def test_the_cookie_has_its_attributes_and_the_database_only_the_digest(self):
        answer = self.telegram_login(self.client)
        (cookie,) = [
            line
            for line in answer.headers.get_list("set-cookie")
            if line.startswith(COOKIE)
        ]
        token = self.client.cookies[COOKIE]
        self.assertEqual(
            set(cookie.split("; ")),
            {f"{COOKIE}={token}", "HttpOnly", "Max-Age=2592000", "Path=/"}
            | {"SameSite=lax", "Secure"},
        )
        self.assertEqual(self.status(token), 200)
        self.assertNotIn(token.encode(), (self.data / accounts.DB_NAME).read_bytes())

    def test_a_signed_out_token_never_works_again(self):
        token = self.signed_in()
        answer = self.logout()
        cookie = answer.headers["set-cookie"]
        for part in (f'{COOKIE}=""', "Max-Age=0", "Path=/", "Secure"):
            self.assertIn(part, cookie)
        self.assertNotIn(COOKIE, self.client.cookies)
        self.assertEqual(self.status(token), 401)
        for cookies in ({}, {"Cookie": f"{COOKIE}={token}"}):
            self.assertEqual(
                self.logout(**cookies).headers["location"], "/login", cookies
            )

    def test_a_sign_out_from_another_site_ends_nothing(self):
        token = self.signed_in()
        answer = self.logout(Origin="https://evil.example.test")
        self.assertEqual(answer.status_code, 403)
        self.assertEqual(self.status(token), 200)

    def test_devices_are_signed_out_one_by_one(self):
        phone, laptop = self.signed_in(self.start()), self.signed_in()
        self.logout()
        self.assertEqual((self.status(phone), self.status(laptop)), (200, 401))

    def test_a_new_sign_in_replaces_the_session_of_this_browser(self):
        other = self.signed_in(self.start())
        first, second = self.signed_in(), self.signed_in()
        self.assertEqual(
            [self.status(token) for token in (other, first, second)], [200, 401, 200]
        )

    def test_a_block_ends_every_session_of_the_user_for_good(self):
        mine = [self.signed_in(self.start()), self.signed_in(self.start())]
        other = self.signed_in(telegram_id=43, sub="sub-2")
        self.act(accounts.disable)
        self.assertEqual([self.status(token) for token in mine], [401, 401])
        self.act(accounts.enable)
        self.assertEqual([self.status(token) for token in mine], [401, 401])
        self.assertEqual(self.status(other), 200)
        self.assertEqual(self.status(self.signed_in(self.start())), 200)

    def test_a_disabled_user_is_refused_even_with_a_session_left(self):
        token = self.signed_in()
        self.sql("UPDATE users SET disabled_at = '2027-01-01'")
        self.assertEqual(self.sql("SELECT count(*) FROM sessions"), [(1,)])
        self.assertEqual(self.status(token), 401)

    def test_a_block_between_the_check_and_the_session_gives_no_cookie(self):
        real = accounts.archive

        def blocked(*args):
            self.act(accounts.disable)
            return real(*args)

        with patch.object(accounts, "archive", blocked):
            answer = self.telegram_login(self.client)
        self.assertEqual(answer.headers["location"], "/login?message=disabled")
        self.assertNotIn(COOKIE, self.client.cookies)
        self.assertEqual(self.sql("SELECT count(*) FROM sessions"), [(0,)])

    def test_both_time_limits(self):
        token = self.signed_in()
        day, minute = timedelta(days=1), timedelta(minutes=1)
        for created, seen, status in (
            (14 * day, 14 * day - minute, 200),
            (14 * day, 14 * day, 401),
            (30 * day - minute, minute, 200),
            (30 * day, minute, 401),
        ):
            with self.subTest(created=created, seen=seen):
                self.age(created, seen)
                self.assertEqual(self.status(token), status)

    def test_use_is_written_once_an_hour_and_never_moves_the_start(self):
        token = self.signed_in()
        for minutes, written in ((59, False), (61, True)):
            self.age(timedelta(days=5), timedelta(minutes=minutes))
            before = self.sql("SELECT created_at, last_seen_at FROM sessions")
            self.assertEqual(self.status(token), 200)
            after = self.sql("SELECT created_at, last_seen_at FROM sessions")
            self.assertEqual(after[0][0], before[0][0])
            self.assertEqual(after != before, written)

    def test_a_sign_in_deletes_the_sessions_that_are_over(self):
        self.signed_in()
        self.age(timedelta(days=20), timedelta(days=14))
        self.signed_in(self.start(), telegram_id=43, sub="sub-2")
        self.assertEqual(self.sql("SELECT count(*) FROM sessions"), [(1,)])

    def test_sessions_outlive_a_restart(self):
        kept, ended = self.signed_in(self.start()), self.signed_in()
        self.logout()
        self.client = self.start()
        self.assertEqual((self.status(kept), self.status(ended)), (200, 401))

    def test_a_signed_cookie_of_an_earlier_version_is_refused_and_deleted(self):
        self.signed_in(self.start())
        ((user_id,),) = self.sql("SELECT id FROM users")
        payload = {"sub": user_id, "exp": datetime.now(UTC) + timedelta(days=300)}
        old = jwt.encode(payload, "test-secret-" * 4, algorithm="HS256")
        self.assertEqual(
            [self.status(old, n) for n in (auth.SESSION, COOKIE)], [401] * 2
        )
        for answer in (self.client.get("/login"), self.telegram_login(self.client)):
            self.assertTrue(
                any(
                    line.startswith(f'{auth.SESSION}=""')
                    for line in answer.headers.get_list("set-cookie")
                )
            )

    def test_over_http_the_cookie_has_no_prefix_and_stays(self):
        self.settings = server_settings(public_url="http://roll.example.test")
        client = self.start()
        client.base_url = self.settings.public_url
        self.telegram_login(client)
        client.get("/login")
        self.assertIn(auth.SESSION, client.cookies)
        self.assertEqual(client.get("/api/rolls").status_code, 200)


class FailureTests(SessionCase):
    """The database fails: no access, but the browser keeps its cookie and can try again."""

    def setUp(self):
        super().setUp()
        self.token = self.signed_in()

    def failing(self, name):
        error = sqlite3.OperationalError("disk I/O error")
        return patch.object(accounts, name, side_effect=error)

    def test_a_failed_check_is_a_server_error_and_no_sign_out(self):
        with self.failing("session"), self.browser() as client:
            answer = client.get(
                "/api/rolls", headers={"Cookie": f"{COOKIE}={self.token}"}
            )
        self.assertEqual(answer.status_code, 500)
        self.assertNotIn("set-cookie", answer.headers)
        self.assertEqual(self.status(self.token), 200)

    def test_a_failed_sign_out_keeps_the_cookie(self):
        with self.failing("end_session"), self.assertLogs("roll.web.server", "ERROR"):
            answer = self.logout()
        self.assertEqual(answer.json()["reason"], "server")
        self.assertNotIn("set-cookie", answer.headers)
        self.assertEqual(self.status(self.token), 200)

    def test_a_failed_sign_in_sets_no_cookie(self):
        client = self.start()
        with self.failing("start_session"), self.assertLogs("roll.web.server", "ERROR"):
            answer = self.telegram_login(client)
        self.assertEqual(answer.json()["reason"], "server")
        self.assertNotIn(COOKIE, client.cookies)

    def test_a_failed_refresh_or_cleanup_does_not_matter(self):
        self.age(timedelta(days=2), timedelta(days=1))
        with self.failing("touch_session"), self.assertLogs("roll.web.auth") as logs:
            self.assertEqual(self.status(self.token), 200)
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("WARNING", "Session not refreshed")],
        )
        with self.failing("delete_old_sessions"), self.assertLogs("roll.web.auth"):
            token = self.signed_in(self.start())
        self.assertEqual(self.status(token), 200)


class StorageTests(AccountsCase):
    def setUp(self):
        super().setUp()
        accounts.set_registration(self.conn, "open")
        self.user = self.sign_in("a")

    def begin(self, digest="d", replaces="", conn=None, user=None):
        return accounts.start_session(
            conn or self.conn, (user or self.user).id, digest, NOW, replaces
        )

    def count(self):
        return self.conn.execute("SELECT count(*) FROM sessions").fetchone()[0]

    def test_only_an_active_user_gets_a_session(self):
        pending = self.sign_in("b", limit=0)
        self.assertIsNone(self.begin(user=pending))
        accounts.disable(self.conn, self.user.id)
        self.assertIsNone(self.begin())
        self.assertEqual(self.count(), 0)

    def test_a_refresh_after_the_end_brings_nothing_back(self):
        self.begin()
        self.assertIsNotNone(accounts.end_session(self.conn, "d"))
        accounts.touch_session(self.conn, "d", NOW)
        self.assertIsNone(accounts.session(self.conn, "d"))
        self.assertIsNone(accounts.end_session(self.conn, "d"))

    def test_a_failed_block_ends_nothing(self):
        self.begin()
        self.conn.execute(
            "CREATE TRIGGER broken BEFORE DELETE ON sessions "
            "BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            accounts.disable(self.conn, self.user.id)
        self.assertTrue(accounts.get(self.conn, self.user.id).active)
        self.assertEqual(self.count(), 1)

    def test_no_session_is_left_when_a_block_meets_sign_ins(self):
        for round in range(15):
            barrier = threading.Barrier(4)
            errors = []

            def run(action):
                try:
                    with closing(accounts.connect(self.data)) as conn:
                        barrier.wait()
                        action(conn)
                except Exception as exc:
                    errors.append(exc)

            def sign_in(number):
                return lambda conn: self.begin(f"{round}-{number}", "old", conn)

            self.begin("old")
            actions = [sign_in(number) for number in range(3)]
            actions.append(lambda conn: accounts.disable(conn, self.user.id))
            threads = [threading.Thread(target=run, args=(a,)) for a in actions]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual((errors, self.count()), ([], 0))
            accounts.enable(self.conn, self.user.id)

    def test_version_2_keeps_its_users_and_can_come_back(self):
        users = accounts.users(self.conn)
        self.begin()
        for _ in range(2):  # down as docs/deployment.md has it, and up again
            self.conn.executescript(
                "BEGIN IMMEDIATE; DROP TABLE sessions; PRAGMA user_version = 2; COMMIT;"
            )
            with closing(accounts.create(self.data)) as conn:
                self.assertEqual(accounts.users(conn), users)
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual((version, self.count()), (accounts.LATEST, 0))
        self.assertEqual(db.migrations(accounts.SCHEMA)[-1][0], 3)


class DependencyTests(unittest.TestCase):
    def test_rl_web_starts_without_the_server_extra(self):
        code = (
            "import sys; sys.modules.update(hub_kit=None, jwt=None, posthog=None); "
            "import roll.web.server"
        )
        done = subprocess.run([sys.executable, "-c", code], capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
