import html
import os
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from hub_kit.auth import telegram

from roll.app.workspace import accounts, archive_db, db, rolls
from roll.web import auth
from roll.web.server import create_app, prepare
from tests.support import PUBLIC, server_settings, sign_in

NAVIGATE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}


class ServerAuthCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.settings = server_settings(owner_id=7)

    def start(self, url=PUBLIC):
        prepare(self.data, self.settings)
        client = TestClient(
            create_app(self.data, 8000, self.settings),
            base_url=url,
            follow_redirects=False,
        )
        self.addCleanup(client.close)
        return client

    def telegram_login(
        self, client, telegram_id=42, sub="sub-1", start="/auth/telegram"
    ):
        """Run the redirect flow with Telegram's answer replaced."""
        started = client.get(start)
        state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
        claims = {
            "sub": sub,
            "id": telegram_id,
            "name": "Ann",
            "preferred_username": "ann",
        }
        with patch.object(telegram, "identity", return_value=claims):
            return client.get(
                f"/auth/telegram/callback?state={state}&code=c", headers=NAVIGATE
            )

    def mode(self, value):
        with closing(accounts.connect(self.data)) as conn:
            accounts.set_registration(conn, value)


class LoginTests(ServerAuthCase):
    def test_without_a_session_the_page_redirects_and_the_api_refuses(self):
        client = self.start()
        self.assertEqual(client.get("/").headers["location"], "/login")
        self.assertEqual(client.get("/api/rolls").status_code, 401)
        self.assertEqual(client.get("/health").json(), {"status": "ok"})
        self.assertIn("Sign in with Telegram", client.get("/login").text)

    def test_invitation_link_from_a_messenger_signs_in(self):
        client = self.start()
        refused = self.telegram_login(client)
        self.assertEqual(refused.headers["location"], "/login?message=invite")
        with closing(accounts.connect(self.data)) as conn:
            code, _ = accounts.issue_invitation(conn)
        self.assertEqual(
            client.get(f"/invite/{code}", headers=NAVIGATE).status_code, 303
        )
        done = self.telegram_login(client)
        self.assertEqual(done.headers["location"], "/")
        self.assertEqual(client.get("/api/rolls").json()["rolls"], [])

    def test_invitation_opened_in_another_browser_signs_in(self):
        # A messenger's built-in browser keeps the invitation cookie; the sign-in runs elsewhere.
        messenger, browser = self.start(), self.start()
        with closing(accounts.connect(self.data)) as conn:
            code, _ = accounts.issue_invitation(conn)
        page = messenger.get(f"/invite/{code}", headers=NAVIGATE).headers["location"]
        button = re.search(r'href="(/auth/telegram[^"]*)"', browser.get(page).text)[1]
        done = self.telegram_login(browser, start=html.unescape(button))
        self.assertEqual(done.headers["location"], "/")

    def test_state_mismatch_is_refused(self):
        client = self.start()
        client.get("/auth/telegram")
        answer = client.get(
            "/auth/telegram/callback?state=forged&code=c", headers=NAVIGATE
        )
        self.assertEqual(answer.headers["location"], "/login?message=telegram")
        self.assertNotIn(self.settings.session_cookie, answer.cookies)

    def test_cookies_of_another_subdomain_are_ignored(self):
        """Names without the prefix, and names that only look like ours to request.cookies."""
        client = self.start()
        user = sign_in(self.data, self.start(), self.settings)
        session = auth.start_session(self.data, user.id)
        callback = "/auth/telegram/callback?state=s&code=c"
        claims = {"sub": "new", "id": 42, "name": "Ann"}
        for prefix in ("__Host-", "", "\xa0__Host-", "\x85__Host-", "\x1c__Host-"):
            sent = f"{prefix}roll_session={session}; {prefix}roll_login=s.n.v"
            headers = NAVIGATE | {"Cookie": sent.encode("latin-1")}
            with (
                self.subTest(prefix),
                patch.object(telegram, "identity", return_value=claims),
            ):
                ours = prefix == "__Host-"
                home = client.get("/", headers=headers)
                self.assertEqual(home.status_code, 200 if ours else 303)
                answer = client.get(callback, headers=headers)
                reason = "invite" if ours else "telegram"  # admitted only by invitation
                self.assertEqual(answer.headers["location"], f"/login?message={reason}")

    def test_a_finished_sign_in_leaves_no_cookie_of_its_steps(self):
        for number, url in enumerate((PUBLIC, "http://roll.example.test")):
            self.settings = server_settings(public_url=url)
            client = self.start(url)
            with closing(accounts.connect(self.data)) as conn:
                code, _ = accounts.issue_invitation(conn)
            steps = {self.settings.cookie_name(n) for n in (auth.LOGIN, auth.INVITE)}
            for invitation, location in (("no", "/login?message=invite"), (code, "/")):
                with self.subTest(url=url, location=location):
                    done = self.telegram_login(
                        client,
                        telegram_id=number,
                        sub=f"sub-{number}",
                        start=f"/auth/telegram?invite={invitation}",
                    )
                    self.assertEqual(done.headers["location"], location)
                    ended = {
                        line.split("=")[0]: line.split("; ")[1:]
                        for line in done.headers.get_list("set-cookie")
                        if "Max-Age=0" in line
                    }
                    self.assertLessEqual(steps, set(ended))
                    for name in steps:
                        # A browser deletes a __Host- cookie only with these attributes.
                        self.assertIn("Path=/", ended[name])
                        self.assertEqual("Secure" in ended[name], url == PUBLIC)
            self.assertEqual(client.get("/api/rolls").status_code, 200)

    def test_pending_user_gets_no_session(self):
        self.settings = server_settings(limit=0)
        client = self.start()
        self.mode("open")
        with self.assertLogs("roll.web.auth", "WARNING") as logs:
            answer = self.telegram_login(client)
        self.assertEqual(answer.headers["location"], "/login?message=pending")
        self.assertEqual([r.reason for r in logs.records], ["pending"])
        self.assertEqual(client.get("/api/rolls").status_code, 401)

    def test_a_refused_sign_in_leaves_its_reason_in_the_log(self):
        client = self.start()
        sign_in(self.data, client, self.settings, sub="sub-1", telegram_id=42)
        with closing(accounts.connect(self.data)) as conn:
            accounts.disable(conn, accounts.users(conn)[0].id)
        for telegram_id, mode, reason in (
            (42, "open", "disabled"),
            (43, "closed", "closed"),
            (43, "invite", "invite"),
        ):
            with self.subTest(reason):
                self.mode(mode)
                with self.assertLogs("roll.web.auth", "WARNING") as logs:
                    answer = self.telegram_login(
                        self.start(), telegram_id, f"sub-{telegram_id - 41}"
                    )
                self.assertEqual(answer.headers["location"], f"/login?message={reason}")
                self.assertEqual(
                    [(r.getMessage(), r.reason) for r in logs.records],
                    [("Sign-in refused", reason)],
                )

    def test_cross_site_requests_reach_only_navigation_pages(self):
        client = self.start()
        sign_in(self.data, client, self.settings)
        self.assertEqual(client.get("/api/rolls", headers=NAVIGATE).status_code, 403)
        self.assertEqual(client.get("/api/rolls").status_code, 200)

    def test_sign_out_needs_the_public_origin(self):
        client = self.start()
        sign_in(self.data, client, self.settings)
        self.assertEqual(client.post("/logout").status_code, 403)
        answer = client.post("/logout", headers={"Origin": PUBLIC})
        self.assertEqual(answer.headers["location"], "/login")
        client.cookies.clear()
        self.assertEqual(client.get("/api/rolls").status_code, 401)

    def test_missing_settings_stop_the_start(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "ROLL_TELEGRAM_CLIENT_ID"):
                auth.Settings.from_env(PUBLIC)

    def test_analytics_settings_are_off_by_default(self):
        env = dict(
            ROLL_TELEGRAM_CLIENT_ID="1",
            ROLL_TELEGRAM_CLIENT_SECRET="x",
        )
        with patch.dict(os.environ, env, clear=True):
            settings = auth.Settings.from_env(PUBLIC)
        self.assertEqual((settings.posthog_key, settings.analytics_exclude), ("", ()))
        env |= dict(ROLL_POSTHOG_KEY=" phc_x ", ROLL_ANALYTICS_EXCLUDE="5, 6,")
        with patch.dict(os.environ, env, clear=True):
            settings = auth.Settings.from_env(PUBLIC)
        self.assertEqual(
            (settings.posthog_key, settings.analytics_exclude), ("phc_x", (5, 6))
        )
        env |= dict(ROLL_ANALYTICS_EXCLUDE="5,@tester")
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "ROLL_ANALYTICS_EXCLUDE"):
                auth.Settings.from_env(PUBLIC)


class IsolationTests(ServerAuthCase):
    def test_users_see_only_their_own_rolls_and_a_disabled_user_is_out(self):
        ann, bob = self.start(), self.start()
        ann_user = sign_in(self.data, ann, self.settings, sub="ann", telegram_id=1)
        sign_in(self.data, bob, self.settings, sub="bob", telegram_id=2)
        made = ann.post(
            "/api/rolls",
            json=dict(
                film="HP5",
                film_iso=400,
                film_format="35mm",
                camera="M6",
                loaded_at="2025-06-02",
            ),
            headers={"Origin": PUBLIC, "X-Roll": "1"},
        )
        self.assertEqual(made.status_code, 200)
        self.assertEqual(len(ann.get("/api/rolls").json()["rolls"]), 1)
        self.assertEqual(bob.get("/api/rolls").json()["rolls"], [])
        self.assertEqual(bob.get(f"/api/sheet/{made.json()['id']}").status_code, 404)

        with closing(accounts.connect(self.data)) as conn:
            accounts.disable(conn, ann_user.id)
        self.assertEqual(ann.get("/api/rolls").status_code, 401)


class AdoptionTests(ServerAuthCase):
    def setUp(self):
        super().setUp()
        archive_db.create_archive(self.data)
        with closing(db.connect(self.data)) as conn:
            self.roll = rolls.create(
                conn, film="HP5", camera="M6", loaded_at="2025-06-02"
            )

    def listed(self, client):
        return [r["id"] for r in client.get("/api/rolls").json()["rolls"]]

    def test_owner_adopts_the_catalog_even_when_registration_is_closed(self):
        client = self.start()
        self.mode("closed")
        self.assertEqual(
            self.telegram_login(client, telegram_id=7).headers["location"], "/"
        )
        self.assertEqual(self.listed(client), [self.roll.id])
        self.assertFalse((self.data / ".roll").exists())

    def test_a_failed_rename_is_retried_instead_of_an_empty_archive(self):
        client = self.start()
        sign_in(self.data, client, self.settings, telegram_id=7)
        with patch.object(accounts.os, "rename", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                client.get("/api/rolls")
        self.assertEqual(self.listed(client), [self.roll.id])

    def test_startup_finishes_an_interrupted_adoption(self):
        client = self.start()
        sign_in(
            self.data, client, self.settings, telegram_id=7
        )  # committed, not moved yet
        prepare(self.data, self.settings)
        self.assertFalse((self.data / ".roll").exists())
        self.assertEqual(self.listed(client), [self.roll.id])


if __name__ == "__main__":
    unittest.main()
