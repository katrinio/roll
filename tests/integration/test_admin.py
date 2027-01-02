from contextlib import closing

from roll.app.workspace import accounts
from tests.support import server_settings, sign_in
from tests.integration.test_auth import ServerAuthCase

TOKEN = {"Authorization": "Bearer admin-token"}


class AdminApiTests(ServerAuthCase):
    def setUp(self):
        super().setUp()
        self.settings = server_settings(owner_id=7, admin_token="admin-token")

    def test_token_is_required_and_no_token_turns_the_api_off(self):
        client = self.start()
        self.assertEqual(client.get("/admin-api/settings").status_code, 401)
        wrong = {"Authorization": "Bearer nope"}
        self.assertEqual(
            client.get("/admin-api/settings", headers=wrong).status_code, 401
        )
        self.settings = server_settings(owner_id=7)
        self.assertEqual(
            self.start().get("/admin-api/settings", headers=TOKEN).status_code, 404
        )

    def test_mode_and_invitation_link_let_a_new_user_in(self):
        client = self.start()
        self.assertEqual(
            client.put(
                "/admin-api/settings", json={"registration": "nope"}, headers=TOKEN
            ).status_code,
            422,
        )
        client.put(
            "/admin-api/settings", json={"registration": "closed"}, headers=TOKEN
        )
        self.assertEqual(
            client.get("/admin-api/settings", headers=TOKEN).json(),
            {"registration": "closed", "analytics_enabled": False},
        )
        client.put(
            "/admin-api/settings", json={"registration": "invite"}, headers=TOKEN
        )
        invitation = client.post("/admin-api/invitations", headers=TOKEN).json()
        self.assertTrue(
            invitation["url"].startswith("https://roll.example.test/invite/")
        )
        with closing(accounts.connect(self.data)) as conn:
            code = invitation["url"].rsplit("/", 1)[1]
            user = accounts.sign_in(
                conn,
                telegram_sub="new",
                telegram_id=3,
                name="New",
                username=None,
                invitation=code,
                limit=5,
                daily_limit=3,
            )
        self.assertTrue(user.active)

    def test_users_are_approved_disabled_and_enabled(self):
        client = self.start()
        with closing(accounts.connect(self.data)) as conn:
            accounts.set_registration(conn, "open")
            pending = accounts.sign_in(
                conn,
                telegram_sub="p",
                telegram_id=3,
                name="P",
                username="p",
                limit=0,
                daily_limit=3,
            )
        users = client.get("/admin-api/users", headers=TOKEN).json()
        self.assertEqual(
            [(u["id"], u["approved_at"], u["telegram_id"], u["email"]) for u in users],
            [(pending.id, None, 3, None)],
        )
        self.assertIsNotNone(
            client.post(f"/admin-api/users/{pending.id}/approve", headers=TOKEN).json()[
                "approved_at"
            ]
        )
        browser = self.start()
        sign_in(self.data, browser, self.settings, sub="p", telegram_id=3, owner=False)
        self.assertEqual(browser.get("/api/rolls").status_code, 200)
        client.post(f"/admin-api/users/{pending.id}/disable", headers=TOKEN)
        self.assertEqual(browser.get("/api/rolls").status_code, 401)
        self.assertIsNone(
            client.post(f"/admin-api/users/{pending.id}/enable", headers=TOKEN).json()[
                "disabled_at"
            ]
        )
        self.assertEqual(
            client.post("/admin-api/users/missing/approve", headers=TOKEN).status_code,
            404,
        )
        self.assertEqual(
            client.post(
                f"/admin-api/users/{pending.id}/delete", headers=TOKEN
            ).status_code,
            422,
        )
