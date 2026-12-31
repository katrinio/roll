import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import tests  # noqa: F401 - a temporary HOME, before Roll reads it
from roll.app.workspace import accounts, db


class AccountsCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.conn = accounts.create(self.data)
        self.addCleanup(self.conn.close)

    def sign_in(self, sub, conn=None, limit=5, daily_limit=3, **kwargs):
        return accounts.sign_in(
            conn or self.conn,
            telegram_sub=sub,
            telegram_id=abs(hash(sub)) % 2**62 + 1,
            name=f"User {sub}",
            username=None,
            limit=limit,
            daily_limit=daily_limit,
            **kwargs,
        )


class DatabaseTests(AccountsCase):
    def test_reopening_keeps_data_and_the_default_mode(self):
        self.assertEqual(accounts.registration(self.conn), "invite")
        accounts.set_registration(self.conn, "open")
        with closing(accounts.create(self.data)) as again:
            self.assertEqual(accounts.registration(again), "open")
            self.assertEqual(
                again.execute("PRAGMA user_version").fetchone()[0], accounts.LATEST
            )

    def test_newer_database_is_refused(self):
        self.conn.execute(f"PRAGMA user_version = {accounts.LATEST + 1}")
        with self.assertRaises(ValueError):
            accounts.create(self.data)

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            accounts.set_registration(self.conn, "public")


def content(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0], [*conn.iterdump()]


class UpgradeTests(AccountsCase):
    """The accounts of the current version, opened by a release that brings the next one."""

    NEXT = accounts.LATEST + 1
    GOOD = "ALTER TABLE users ADD COLUMN note TEXT;\nUPDATE users SET name = 'New';\n"
    BROKEN = GOOD + "INSERT INTO missing VALUES (1);"

    def setUp(self):
        super().setUp()
        accounts.set_registration(self.conn, "open")
        for name, answer in (("yes", True), ("no", False), ("unasked", None)):
            user = self.sign_in(name)
            if answer is not None:
                accounts.set_analytics_consent(self.conn, user.id, answer)
        accounts.disable(self.conn, user.id)
        accounts.issue_invitation(self.conn)
        self.path = self.data / accounts.DB_NAME
        self.backups = self.data / "backups"
        self.users = accounts.users(self.conn)
        self.before = content(self.path)

    def start(self, sql):
        """What rl serve does first, with sql as the next migration."""
        steps = [*db.migrations(accounts.SCHEMA), (self.NEXT, sql)]
        with (
            patch.object(db, "migrations", return_value=steps),
            patch.object(accounts, "LATEST", self.NEXT),
        ):
            accounts.create(self.data).close()

    def test_the_copy_brings_the_accounts_back_and_is_upgraded_again(self):
        self.start(self.GOOD)
        upgraded = content(self.path)
        self.assertEqual(upgraded[0], self.NEXT)
        (copy,) = self.backups.iterdir()
        self.assertRegex(copy.name, rf"^auth-.*-v{accounts.LATEST}\.db$")
        self.assertEqual(content(copy), self.before)

        self.conn.close()
        shutil.copy(copy, self.path)
        with closing(accounts.create(self.data)) as conn:
            self.assertEqual(accounts.users(conn), self.users)
        self.assertEqual(content(self.path), self.before)
        self.start(self.GOOD)
        self.assertEqual(content(self.path), upgraded)

    def test_a_failure_midway_keeps_the_accounts_and_their_copy(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.start(self.BROKEN)
        self.assertEqual(content(self.path), self.before)
        (copy,) = self.backups.iterdir()
        self.assertEqual(content(copy), self.before)
        self.start(self.GOOD)
        self.assertEqual(content(self.path)[0], self.NEXT)

    def test_only_the_owner_can_read_a_copy_from_its_first_byte(self):
        modes = []

        def replace(source, target):
            modes.append(stat.S_IMODE(source.stat().st_mode))
            os.rename(source, target)

        self.addCleanup(os.umask, os.umask(0))
        with patch.object(db.os, "replace", replace):
            self.start(self.GOOD)
        (copy,) = self.backups.iterdir()
        self.assertEqual([*modes, stat.S_IMODE(copy.stat().st_mode)], [0o600, 0o600])

    def test_a_failed_copy_leaves_no_file_and_no_upgrade(self):
        with patch.object(db.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.start(self.GOOD)
        self.assertEqual([*self.backups.iterdir()], [])
        self.assertEqual(content(self.path), self.before)

    def test_without_a_copy_nothing_is_upgraded(self):
        self.backups.write_text("a file where the folder should be")
        with self.assertRaises(FileExistsError):
            self.start(self.GOOD)
        self.assertEqual(content(self.path), self.before)

    def test_a_start_without_an_upgrade_makes_no_copy(self):
        accounts.create(self.data).close()
        self.assertFalse(self.backups.exists())
        self.start(self.GOOD)
        self.start(self.GOOD)
        self.assertEqual(len([*self.backups.iterdir()]), 1)

    def test_version_1_keeps_its_users_and_asks_them_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / accounts.DB_NAME
            with closing(sqlite3.connect(path)) as old:
                old.executescript(
                    db.migrations(accounts.SCHEMA)[0][1]
                    + "PRAGMA user_version = 1;"
                    + "INSERT INTO users (id, telegram_id, name, created_at, approved_at)"
                    "VALUES ('u', 5, 'Ann', '2025-01-01', '2025-01-02');"
                )
            before = content(path)
            with closing(accounts.create(Path(tmp))) as conn:
                [user] = accounts.users(conn)
            (copy,) = (Path(tmp) / "backups").iterdir()
            self.assertEqual(content(copy), before)
        self.assertEqual((user.id, user.name, user.active), ("u", "Ann", True))
        self.assertEqual((user.analytics_consent, user.analytics_id), (None, None))


class RegistrationTests(AccountsCase):
    def test_closed_refuses_new_users(self):
        accounts.set_registration(self.conn, "closed")
        with self.assertRaisesRegex(accounts.RegistrationRefused, "closed"):
            self.sign_in("a")
        self.assertEqual(accounts.users(self.conn), [])

    def test_invite_mode_needs_a_valid_code(self):
        code, _ = accounts.issue_invitation(self.conn)
        for invitation in ["", "wrong"]:
            with (
                self.subTest(invitation),
                self.assertRaisesRegex(accounts.RegistrationRefused, "invite"),
            ):
                self.sign_in("a", invitation=invitation)
        self.assertTrue(self.sign_in("a", invitation=code).active)
        with self.assertRaisesRegex(accounts.RegistrationRefused, "invite"):
            self.sign_in("b", invitation=code)

    def test_expired_code_is_refused(self):
        code, _ = accounts.issue_invitation(self.conn)
        self.conn.execute(
            "UPDATE invitations SET expires_at = '2000-01-01T00:00:00+00:00'"
        )
        with self.assertRaises(accounts.RegistrationRefused):
            self.sign_in("a", invitation=code)

    def test_a_code_works_once_across_connections(self):
        code, _ = accounts.issue_invitation(self.conn)
        with closing(accounts.create(self.data)) as other:
            self.sign_in("a", invitation=code)
            with self.assertRaises(accounts.RegistrationRefused):
                self.sign_in("b", conn=other, invitation=code)

    def test_open_mode_approves_within_the_daily_limit_and_keeps_the_rest_pending(self):
        accounts.set_registration(self.conn, "open")
        self.assertTrue(self.sign_in("a", daily_limit=1).active)
        pending = self.sign_in("b", daily_limit=1)
        self.assertIsNone(pending.approved_at)
        self.assertEqual(len(accounts.users(self.conn)), 2)

    def test_total_limit_applies_to_invited_users_too(self):
        accounts.set_registration(self.conn, "open")
        self.sign_in("a", limit=1)
        accounts.set_registration(self.conn, "invite")
        code, _ = accounts.issue_invitation(self.conn)
        self.assertIsNone(self.sign_in("b", limit=1, invitation=code).approved_at)

    def test_pending_user_is_approved_on_a_later_sign_in_within_the_limits(self):
        accounts.set_registration(self.conn, "open")
        user = self.sign_in("a", limit=0)
        self.assertIsNone(user.approved_at)
        self.assertTrue(self.sign_in("a").active)

    def test_pending_user_needs_a_code_once_the_mode_is_invite(self):
        accounts.set_registration(self.conn, "open")
        self.sign_in("a", limit=0)
        accounts.set_registration(self.conn, "invite")
        self.assertIsNone(self.sign_in("a").approved_at)
        code, _ = accounts.issue_invitation(self.conn)
        self.assertTrue(self.sign_in("a", invitation=code).active)

    def test_a_new_sub_for_the_same_telegram_id_finds_the_user(self):
        code, _ = accounts.issue_invitation(self.conn)
        first = self.sign_in("a", invitation=code)
        again = accounts.sign_in(
            self.conn,
            telegram_sub="other-client",
            telegram_id=first.telegram_id,
            name="A",
            username=None,
            limit=5,
            daily_limit=3,
        )
        self.assertEqual((again.id, again.telegram_sub), (first.id, "other-client"))

    def test_known_user_signs_in_without_a_code_and_keeps_the_id(self):
        code, _ = accounts.issue_invitation(self.conn)
        first = self.sign_in("a", invitation=code)
        accounts.set_registration(self.conn, "closed")
        again = accounts.sign_in(
            self.conn,
            telegram_sub="a",
            telegram_id=7,
            name="Renamed",
            username="r",
            limit=5,
            daily_limit=3,
        )
        self.assertEqual(
            (again.id, again.name, again.username, again.active),
            (first.id, "Renamed", "r", True),
        )

    def test_owner_is_approved_in_closed_mode_and_over_the_limits(self):
        accounts.set_registration(self.conn, "closed")
        self.assertTrue(self.sign_in("me", limit=0, owner=True).active)


class AdminTests(AccountsCase):
    def setUp(self):
        super().setUp()
        accounts.set_registration(self.conn, "open")
        self.user = self.sign_in("a", limit=0)

    def test_approve_ignores_the_limits(self):
        self.assertTrue(accounts.approve(self.conn, self.user.id).active)

    def test_disable_and_enable(self):
        accounts.approve(self.conn, self.user.id)
        self.assertFalse(accounts.disable(self.conn, self.user.id).active)
        self.assertFalse(self.sign_in("a").active)
        self.assertTrue(accounts.enable(self.conn, self.user.id).active)

    def test_unknown_user_is_a_lookup_error(self):
        for action in [accounts.approve, accounts.disable, accounts.enable]:
            with self.subTest(action.__name__), self.assertRaises(LookupError):
                action(self.conn, "missing")

    def test_only_the_digest_of_a_code_is_stored(self):
        code, expires_at = accounts.issue_invitation(self.conn)
        stored = self.conn.execute(
            "SELECT digest, expires_at FROM invitations"
        ).fetchall()
        self.assertEqual(len(stored), 1)
        self.assertNotIn(code, stored[0])
        self.assertEqual(stored[0][1], expires_at)


if __name__ == "__main__":
    unittest.main()
