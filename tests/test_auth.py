import json
import os
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from roll.app.workspace import accounts, archive_db, db, rolls
from roll.web import auth, telegram
from roll.web.server import create_app, prepare
from tests.support import PUBLIC, server_settings, sign_in

NAVIGATE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}


def signed_token(key, kid="k1", **claims):
    now = int(time.time())
    payload = {
        "iss": telegram.ISSUER,
        "aud": "123",
        "sub": "sub-1",
        "id": 42,
        "iat": now,
        "exp": now + 60,
        "nonce": "n",
        **claims,
    }
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid})


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.keys = {"keys": [{**jwk, "kid": "k1"}]}

    def identity(self, id_token):
        def handler(request):
            if request.url.path == "/token":
                return httpx.Response(200, json={"id_token": id_token})
            return httpx.Response(200, json=self.keys)

        return telegram.identity(
            "123", "secret", "cb", "code", "v", "n", httpx.MockTransport(handler)
        )

    def test_valid_token_gives_the_numeric_id(self):
        claims = self.identity(signed_token(self.key, id="42"))
        self.assertEqual((claims["sub"], claims["id"]), ("sub-1", 42))

    def test_forged_or_foreign_tokens_are_refused(self):
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cases = {
            "other key": signed_token(other),
            "unknown kid": signed_token(self.key, kid="k2"),
            "audience": signed_token(self.key, aud="999"),
            "issuer": signed_token(self.key, iss="https://evil.test"),
            "nonce": signed_token(self.key, nonce="replayed"),
            "expired": signed_token(self.key, exp=int(time.time()) - 600),
            "user id": signed_token(self.key, id="-1"),
        }
        for name, token in cases.items():
            with self.subTest(name), self.assertRaises((ValueError, jwt.PyJWTError)):
                self.identity(token)


class ServerAuthCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.settings = server_settings(owner_id=7)

    def start(self):
        prepare(self.data, self.settings)
        client = TestClient(
            create_app(self.data, 8000, self.settings),
            base_url=PUBLIC,
            follow_redirects=False,
        )
        self.addCleanup(client.close)
        return client

    def telegram_login(self, client, telegram_id=42, sub="sub-1"):
        """Run the redirect flow with Telegram's answer replaced."""
        started = client.get("/auth/telegram")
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

    def test_state_mismatch_is_refused(self):
        client = self.start()
        client.get("/auth/telegram")
        answer = client.get(
            "/auth/telegram/callback?state=forged&code=c", headers=NAVIGATE
        )
        self.assertEqual(answer.headers["location"], "/login?message=telegram")
        self.assertNotIn(auth.SESSION, answer.cookies)

    def test_pending_user_gets_no_session(self):
        self.settings = server_settings(limit=0)
        client = self.start()
        self.mode("open")
        answer = self.telegram_login(client)
        self.assertEqual(answer.headers["location"], "/login?message=pending")
        self.assertEqual(client.get("/api/rolls").status_code, 401)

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
        with patch.dict(os.environ, {"ROLL_SECRET": "s"}, clear=True):
            with self.assertRaisesRegex(ValueError, "ROLL_TELEGRAM_CLIENT_ID"):
                auth.Settings.from_env(PUBLIC)
        short = dict(
            ROLL_SECRET="s",
            ROLL_TELEGRAM_CLIENT_ID="1",
            ROLL_TELEGRAM_CLIENT_SECRET="x",
        )
        with patch.dict(os.environ, short, clear=True):
            with self.assertRaisesRegex(ValueError, "32 characters"):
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
