"""Analytics of rl serve, checked on the requests the real SDK sends to a local server."""

import gzip
import json
import sqlite3
import subprocess
import threading
import time
import unittest
import uuid
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fastapi.testclient import TestClient

from roll.app.workspace import accounts, db, rolls
from roll.web import analytics
from roll.web.server import create_app, prepare
from tests.support import PUBLIC, server_settings, sign_in
from tests.test_auth import ServerAuthCase
from tests.test_server import encoded, jpeg
from tests.test_tiff_decoder import NODE, ROOT, node_available

OWNER, TESTER = 7, 8
FILM = dict(film="HP5", film_iso=400, film_format="35mm")


class PostHogStub(ThreadingHTTPServer):
    """Answers like PostHog, or fails: status 500, or no answer until released."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests, self.status, self.hang = [], 200, None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def events(self):
        return [
            event for _, body in self.requests for event in json.loads(body)["batch"]
        ]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        self.server.requests.append((str(self.headers), body.decode()))
        if self.server.hang:
            self.server.hang.wait(20)
            return
        results = {e["uuid"]: {"result": "ok"} for e in json.loads(body)["batch"]}
        answer = json.dumps({"results": results}).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *args):
        pass


class AnalyticsCase(ServerAuthCase):
    def setUp(self):
        super().setUp()
        self.stub = PostHogStub()
        self.addCleanup(self.stub.server_close)
        self.addCleanup(self.stub.shutdown)
        self.sdk = None
        real = analytics.Posthog

        def connect(*args, **kwargs):
            self.sdk = real(*args, **kwargs)
            self.addCleanup(self.sdk.shutdown)
            return self.sdk

        for change in (
            patch.object(
                analytics, "HOST", f"http://127.0.0.1:{self.stub.server_port}"
            ),
            patch.object(analytics, "Posthog", connect),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.use()

    def use(self, **changes):
        values = dict(
            owner_id=OWNER, posthog_key="phc_test", analytics_exclude=(TESTER,)
        )
        self.settings = server_settings(**{**values, **changes})
        self.client = self.start()

    def user(self, sub="guest", telegram_id=1, allow=None):
        """Sign in; allow answers the consent question and forgets the events of that."""
        self.client.cookies.clear()  # a Telegram sign-in sets the cookie for the domain
        user = sign_in(self.data, self.client, self.settings, sub, telegram_id)
        if allow is not None:
            self.assertEqual(self.post("analytics", allow=allow).status_code, 200)
            self.sent()
        return self.stored(user.id)

    def stored(self, user_id):
        with closing(accounts.connect(self.data)) as conn:
            return accounts.get(conn, user_id)

    def catalog(self, user):
        return closing(db.connect(self.data / "users" / user.id))

    def post(self, path, /, **data):
        headers = {"Origin": PUBLIC, "X-Roll": "1"}
        return self.client.post("/api/" + path, json=data, headers=headers)

    def sent(self):
        """The events sent since the last call."""
        if self.sdk:
            self.sdk.flush(5)
        events = self.stub.events
        self.stub.requests.clear()
        return events

    def said(self):
        """The same as (name, own properties) pairs, without what the SDK adds."""
        return [
            (e["event"], {k: v for k, v in e["properties"].items() if k[0] != "$"})
            for e in self.sent()
        ]


class ConsentTests(AnalyticsCase):
    def test_nothing_is_sent_before_consent_or_after_a_refusal(self):
        self.user()
        self.assertEqual(self.client.get("/api/rolls").json()["analytics"], "ask")
        self.post("stock", **FILM, quantity=2)
        self.assertEqual(
            self.post("analytics", allow=False).json(), {"analytics": "off"}
        )
        self.post("stock", **FILM, quantity=2)
        self.post("usage", event="section_opened", section="fridge")
        item = self.client.get("/api/stock").json()["stock"][0]
        self.assertEqual(self.post(f"stock/{item['id']}/fail").status_code, 200)
        self.assertEqual(self.sent(), [])

    def test_first_consent_is_dated_now_and_not_repeated(self):
        user = self.user()
        with closing(accounts.connect(self.data)) as conn:
            conn.execute("UPDATE users SET created_at = '2025-01-01T00:00:00+00:00'")
        before = datetime.now(UTC)
        self.assertEqual(self.post("analytics", allow=True).json(), {"analytics": "on"})
        events = self.sent()
        self.assertEqual(
            [e["event"] for e in events], ["analytics_started", "visit_started"]
        )
        for event in events:
            self.assertGreaterEqual(datetime.fromisoformat(event["timestamp"]), before)
        self.assertNotIn("2025-01-01", json.dumps(events))
        first = self.stored(user.id).analytics_id
        self.assertEqual({e["distinct_id"] for e in events}, {first})
        self.assertNotEqual(first, user.id)

        self.post("analytics", allow=False)
        self.post("stock", **FILM, quantity=1)
        self.assertEqual(self.sent(), [])
        self.post("analytics", allow=True)
        self.post("stock", **FILM, quantity=1)
        self.assertEqual([name for name, _ in self.said()], ["film_stocked"])
        self.assertEqual(self.stored(user.id).analytics_id, first)

    def test_asking_again_keeps_the_id_and_the_first_consent(self):
        user = self.user(allow=True)
        with closing(accounts.connect(self.data)) as conn:
            conn.execute(
                "UPDATE users SET analytics_consent = NULL, analytics_consent_at = NULL"
            )
        self.assertEqual(self.client.get("/api/rolls").json()["analytics"], "ask")
        self.post("stock", **FILM, quantity=1)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.post("analytics", allow=True).json(), {"analytics": "on"})
        self.post("stock", **FILM, quantity=1)
        events = self.sent()
        self.assertEqual([e["event"] for e in events], ["film_stocked"])
        self.assertEqual(events[0]["distinct_id"], user.analytics_id)

    def test_an_existing_user_starts_as_in_use(self):
        self.user("new", 1)
        self.post("analytics", allow=True)
        self.assertEqual(
            self.said()[0],
            ("analytics_started", {"catalog": "empty", "rolls_total": 0}),
        )
        self.user("old", 2)
        self.post("rolls", **FILM, camera="M6", loaded_at="2025-06-02")
        self.post("analytics", allow=True)
        self.assertEqual(
            self.said()[0],
            ("analytics_started", {"catalog": "in_use", "rolls_total": 1}),
        )

    def test_visits_are_split_by_a_pause(self):
        with patch.object(analytics.time, "monotonic", return_value=1000.0) as clock:
            self.user(allow=True)
            for _ in range(3):  # reloads
                self.client.get("/api/rolls")
            clock.return_value += 29 * 60
            self.client.get("/api/stock")
            self.assertEqual(self.said(), [])
            clock.return_value += 31 * 60
            self.client.get("/api/rolls")
            self.client.get("/api/stock")
        self.assertEqual(self.said(), [("visit_started", {})])

    def test_two_accounts_in_one_browser_stay_apart(self):
        ann, bob = self.user("ann", 1, allow=True), self.user("bob", 2, allow=True)
        self.assertNotEqual(ann.analytics_id, bob.analytics_id)
        for user in (ann, bob):
            sign_in(self.data, self.client, self.settings, user.name, user.telegram_id)
            self.post("stock", **FILM, quantity=1)
            self.assertEqual(
                {e["distinct_id"] for e in self.sent()}, {user.analytics_id}
            )

    def test_signing_in_again_is_reported_once_with_the_same_id(self):
        user = self.user("sub-1", 42, allow=True)
        self.assertEqual(self.telegram_login(self.client).headers["location"], "/")
        [event] = self.sent()
        self.assertEqual(
            (event["event"], event["distinct_id"]), ("signed_in", user.analytics_id)
        )


class ExclusionTests(AnalyticsCase):
    def use_everything(self):
        self.client.get("/api/rolls")
        roll = self.post("rolls", **FILM, camera="M6", loaded_at="2025-06-02").json()
        self.post(f"rolls/{roll['id']}/status", status="processing", expected="loaded")
        self.post("usage", event="section_opened", section="fridge")

    def test_owner_and_test_accounts_send_nothing_even_with_a_stored_consent(self):
        for name, telegram_id in (("owner", OWNER), ("tester", TESTER)):
            with self.subTest(name):
                user = self.user(name, telegram_id)
                self.assertEqual(self.post("analytics", allow=True).status_code, 404)
                with closing(accounts.connect(self.data)) as conn:
                    accounts.set_analytics_consent(conn, user.id, True)
                self.assertIsNone(self.client.get("/api/rolls").json()["analytics"])
                self.use_everything()
                self.telegram_login(self.client, telegram_id=telegram_id, sub=name)
                self.assertEqual(self.sent(), [])
        self.user("guest", 1, allow=True)  # the same requests of a guest do count
        self.use_everything()
        self.assertEqual(
            [name for name, _ in self.said()],
            ["roll_created", "roll_lifecycle_transition", "section_opened"],
        )

    def test_without_a_key_or_an_owner_analytics_is_off(self):
        for changes in (dict(posthog_key=""), dict(owner_id=None)):
            with self.subTest(changes):
                self.sdk = None
                self.use(**changes)
                user = self.user()
                with closing(accounts.connect(self.data)) as conn:
                    accounts.set_analytics_consent(conn, user.id, True)
                self.assertIsNone(self.client.get("/api/rolls").json()["analytics"])
                self.use_everything()
                self.assertIsNone(self.sdk)
                self.assertEqual(self.stub.requests, [])


class AdminStatusTests(AnalyticsCase):
    """What the admin API tells cockpit."""

    def admin(self, path):
        headers = {"Authorization": "Bearer admin-token"}
        return self.client.get("/admin-api/" + path, headers=headers).json()

    def test_status_is_the_answer_whether_analytics_is_on_or_off(self):
        self.use(admin_token="admin-token")
        with closing(accounts.connect(self.data)) as conn:
            for number, (name, consent) in enumerate(
                (("yes", True), ("no", False), ("new", None)), start=20
            ):
                user = self.user(name, number)
                if consent is not None:
                    accounts.set_analytics_consent(conn, user.id, consent)
            # A stored consent does not count for an excluded account.
            for name, telegram_id in (("owner", OWNER), ("tester", TESTER)):
                user = self.user(name, telegram_id)
                accounts.set_analytics_consent(conn, user.id, True)
            user = self.user("no telegram id", 30)
            accounts.set_analytics_consent(conn, user.id, True)
            conn.execute("UPDATE users SET telegram_id = NULL WHERE id = ?", (user.id,))
        expected = {
            "yes": "on",
            "no": "off",
            "new": "ask",
            "owner": "excluded",
            "tester": "excluded",
            "no telegram id": "excluded",
        }
        for changes, enabled, statuses in (
            ({}, True, expected),
            (dict(posthog_key=""), False, expected),
            # Without an owner nobody can tell their account from the others.
            (dict(owner_id=None), False, expected | {"owner": "on"}),
        ):
            with self.subTest(changes):
                self.use(admin_token="admin-token", **changes)
                self.assertIs(self.admin("settings")["analytics_enabled"], enabled)
                users = self.admin("users")
                self.assertEqual({u["name"]: u["analytics"] for u in users}, statuses)
        self.assertEqual(self.sent(), [])

    def test_the_answer_carries_no_key_id_or_time_of_consent(self):
        self.use(admin_token="admin-token")
        user = self.user(allow=True)
        [answer] = self.admin("users")
        self.assertEqual(
            set(answer),
            {"id", "name", "username", "telegram_id", "email", "created_at"}
            | {"approved_at", "disabled_at", "analytics"},
        )
        text = json.dumps([answer, self.admin("settings")])
        self.assertNotIn(user.analytics_id, text)
        self.assertNotIn("phc_test", text)


class EventTests(AnalyticsCase):
    def test_each_action_reports_its_event_once(self):
        user = self.user(allow=True)
        lens = "Helios · 58mm · f/2"

        def stock_id(index=0):
            return self.client.get("/api/stock").json()["stock"][index]["id"]

        def roll_id():
            return self.client.get("/api/rolls").json()["rolls"][0]["id"]

        def created(method, source, new_camera, lenses, total):
            facts = dict(new_camera=new_camera, lenses_count=lenses, rolls_total=total)
            return "roll_created", dict(method=method, source=source, **facts)

        def move(status, expected, **data):
            return self.post(
                f"rolls/{roll_id()}/status", status=status, expected=expected, **data
            )

        def moved(old, new, trigger="button"):
            facts = dict(from_status=old, to_status=new, trigger=trigger)
            return "roll_lifecycle_transition", facts

        loaded = dict(loaded_at="2025-06-02")
        sheet = dict(image=encoded(jpeg()))
        steps = [
            (
                lambda: self.post(
                    "cameras", name="F3", interchangeable=True, mount="F", new=True
                ),
                [("equipment_added", {"kind": "camera"})],
            ),
            (
                lambda: self.post("cameras", name="F3", interchangeable=False),
                [("equipment_edited", {"kind": "camera"})],
            ),
            (
                lambda: self.post(
                    "lenses", name="Helios", focal="58", aperture="2", mount="M42"
                ),
                [("equipment_added", {"kind": "lens"})],
            ),
            (
                lambda: self.post(
                    "lenses/1", name="Helios", focal="58", aperture="2", mount="F"
                ),
                [("equipment_edited", {"kind": "lens"})],
            ),
            (
                lambda: self.post("adapters", lens_mount="M42", camera_mount="F"),
                [("equipment_added", {"kind": "adapter"})],
            ),
            (
                lambda: self.post("stock", **FILM, quantity=3),
                [("film_stocked", {"quantity": 3, "method": "form"})],
            ),
            (
                lambda: self.post(f"stock/{stock_id()}", restock=1),
                [("film_stocked", {"quantity": 1, "method": "plus_one"})],
            ),
            (
                lambda: self.post(
                    f"stock/{stock_id()}", quantity=9, expected=4, comment="x"
                ),
                [("stock_edited", {"fields": ["comment", "quantity"]})],
            ),
            (
                lambda: self.post(
                    "films/edit",
                    **dict(FILM, film="HP5 Plus"),
                    previous="HP5 · ISO 400 · 35mm",
                    stock_id=stock_id(),
                    expected=9,
                    quantity=8,
                    comment="y",
                ),
                [("stock_edited", {"fields": ["comment", "film", "quantity"]})],
            ),
            # Saved without a change.
            (
                lambda: self.post(
                    "films/edit",
                    previous="HP5 Plus · ISO 400 · 35mm",
                    stock_id=stock_id(),
                    expected=8,
                ),
                [],
            ),
            (
                lambda: self.post(f"stock/{stock_id()}/load", camera="f3", **loaded),
                [created("stock", "fridge", False, 0, 1)],
            ),
            (
                lambda: self.post(
                    "films/edit",
                    previous="HP5 Plus · ISO 400 · 35mm",
                    roll_id=roll_id(),
                    name="Kyoto",
                    comment="z",
                ),
                [("roll_edited", {"fields": ["comment", "name"], "place": "fridge"})],
            ),
            (
                lambda: move("processing", "loaded"),
                [moved("loaded", "processing")],
            ),
            (
                lambda: move("failed", "processing", failed_comment="Torn in half"),
                [moved("processing", "failed")],
            ),
            (
                lambda: move("processing", "failed"),
                [moved("failed", "processing")],
            ),
            (
                lambda: self.post(
                    f"stock/{stock_id()}/fail", failed_comment="Torn in half"
                ),
                [moved("available", "failed")],
            ),
            (
                lambda: self.post(f"stock/{stock_id(-1)}/restore"),
                [moved("failed", "available")],
            ),
            (
                lambda: self.post(
                    "rolls", **FILM, camera="M6", loaded_at="2025-07-01", lenses=[lens]
                ),
                [created("manual", "new", True, 1, 2)],
            ),
            (
                lambda: self.post(f"rolls/{roll_id()}/sheet", **sheet),
                [
                    moved("loaded", "processing", "sheet"),
                    moved("processing", "archived", "sheet"),
                    ("contact_sheet_saved", {"method": "attach"}),
                ],
            ),
            (
                lambda: self.post(f"rolls/{roll_id()}/sheet", **sheet),
                [("contact_sheet_saved", {"method": "replace"})],
            ),
            (
                lambda: self.post(
                    f"rolls/{roll_id()}",
                    **FILM,
                    comment="x",
                    keywords=["a"],
                    keywords_seen=[],
                ),
                [
                    (
                        "roll_edited",
                        {"fields": ["comment", "film", "keywords"], "place": "form"},
                    )
                ],
            ),
            (
                lambda: self.post(f"tags/{roll_id()}", value="b"),
                [("roll_edited", {"fields": ["keywords"], "place": "tags"})],
            ),
            (
                lambda: self.post(
                    "import", **FILM, **sheet, **loaded, name="Kyoto", camera="M6"
                ),
                [
                    created("import", "new", False, 0, 3),
                    ("contact_sheet_saved", {"method": "import"}),
                ],
            ),
            # Taken from the stock and archived at once: a roll is made, nothing moves.
            (
                lambda: self.post(
                    f"stock/{stock_id()}/import", **sheet, **loaded, camera="M6"
                ),
                [
                    created("import", "fridge", False, 0, 4),
                    ("contact_sheet_saved", {"method": "import"}),
                ],
            ),
        ]
        for number, (act, expected) in enumerate(steps):
            with self.subTest(number=number, expected=expected):
                self.assertEqual(act().status_code, 200)
                self.assertEqual(self.said(), expected)
        with self.catalog(user) as conn:
            self.assertEqual(len(rolls.list_all(conn)), 4)

    def test_a_repeated_request_is_counted_once(self):
        self.user(allow=True)
        self.post("stock", **FILM, quantity=5)
        item = self.client.get("/api/stock").json()["stock"][0]["id"]
        common = dict(camera="M6", loaded_at="2025-06-02")
        sheet = dict(image=encoded(jpeg()))
        self.sent()
        for number, (path, data) in enumerate(
            (
                ("rolls", FILM),
                (f"stock/{item}/load", {}),
                ("import", FILM | sheet),
                (f"stock/{item}/import", sheet),
            )
        ):
            with self.subTest(path):
                request = str(uuid.UUID(int=number << 64))
                for _ in range(2):
                    answer = self.post(path, **data, **common, request_id=request)
                    self.assertEqual(answer.status_code, 200)
                answer = self.post(path, **data, **common, lenses=["X"], request_id=request)  # fmt: skip
                self.assertEqual(answer.status_code, 409)
                events = [event for event, _ in self.said()]
                self.assertEqual(events.count("roll_created"), 1)
                self.assertEqual(events.count("contact_sheet_saved"), int("image" in data))  # fmt: skip

    def test_a_refused_action_reports_nothing(self):
        self.user(allow=True)
        roll = self.post("rolls", **FILM, camera="M6", loaded_at="2025-06-02").json()
        self.post("stock", **dict(FILM, film="Gold"), quantity=1)
        self.sent()
        for path, data, status in (
            ("rolls", dict(film="Unknown", camera="M6", loaded_at="2025-06-02"), 400),
            ("rolls", dict(**FILM, camera="M6", loaded_at="yesterday"), 400),
            ("stock", dict(**FILM, quantity=0), 400),
            ("stock/99/load", dict(camera="M6", loaded_at="2025-06-02"), 409),
            ("stock/99/fail", dict(failed_comment="Torn"), 409),
            ("stock/99/restore", {}, 409),
            ("films/edit", dict(previous="HP5", stock_id=99, comment="x"), 409),
            # Gold is saved: joining it was not confirmed.
            (
                "films/edit",
                dict(FILM, film="Gold", previous=roll["film"], roll_id=roll["id"]),
                409,
            ),
            ("rolls/none/status", dict(status="failed", expected="loaded"), 404),
            # A stale page, a repeated click and a move that does not exist.
            (
                f"rolls/{roll['id']}/status",
                dict(status="failed", expected="processing", failed_comment="Torn"),
                409,
            ),
            (
                f"rolls/{roll['id']}/status",
                dict(status="archived", expected="loaded"),
                400,
            ),
            ("rolls/none/sheet", dict(image=encoded(jpeg())), 404),
            (
                "import",
                dict(**FILM, image="", name="x", camera="M6", loaded_at="2025-06-02"),
                400,
            ),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.post(path, **data).status_code, status)
        self.assertEqual(self.sent(), [])

    def test_browser_events_carry_only_fixed_words(self):
        self.assertEqual(
            self.post("usage", event="section_opened", section="roll").status_code, 401
        )
        self.user(allow=True)
        good = [
            ("sheet_prepared", dict(outcome="ready", format="tiff")),
            ("sheet_prepared", dict(outcome="no_files")),
            ("section_opened", dict(section="camera")),
            ("section_opened", dict(section="lens")),
            ("section_opened", dict(section="load")),
            ("save_failed", dict(operation="attach", reason="network")),
            ("archive_searched", dict(tool="search", found=False)),
            ("archive_searched", dict(tool="filter", field="film", found=True)),
            ("settings_menu_opened", {}),
        ]
        for event, values in good:
            self.assertEqual(self.post("usage", event=event, **values).status_code, 200)
        self.assertEqual(self.said(), good)
        for values in (
            dict(event="roll_created", method="manual"),
            dict(event="section_opened", section="camera/Leica M6"),
            dict(event="section_opened", section="roll", name="Kyoto"),
            dict(event="archive_searched", tool="search", found=True, query="Kir"),
            dict(event="save_failed", operation="stock", reason="No film HP5"),
            dict(
                event="save_failed",
                operation="stock",
                reason="server",
                detail="disk full",
            ),
            dict(event="archive_searched", tool="filter", field="HP5", found=True),
            dict(event="settings_menu_opened", item="Sign out"),
        ):
            with self.subTest(values):
                self.assertEqual(self.post("usage", **values).status_code, 422)
        self.assertEqual(self.sent(), [])


class SaveFailedTests(AnalyticsCase):
    def test_the_server_gives_the_reason_as_a_fixed_code(self):
        self.user()
        loaded = dict(camera="M6", loaded_at="2025-06-02")
        sheet = dict(image=encoded(jpeg()))
        roll = self.post("rolls", **FILM, **loaded).json()["id"]
        full = patch(
            "roll.app.workspace.server_catalog.NamedTemporaryFile",
            side_effect=OSError(28, "No space left on device"),
        )
        locked = patch(
            "roll.web.server.rolls.create",
            side_effect=sqlite3.OperationalError("database is locked"),
        )
        wrong = {**loaded, "loaded_at": "yesterday"}
        for path, data, broken, answer in (
            ("rolls", {**FILM, **wrong}, None, (400, "validation")),
            (f"rolls/{roll}/sheet", dict(image="aGk="), None, (400, "validation")),
            ("import", {**FILM, **loaded, **sheet, "name": "x"}, full, (400, "server")),
            (f"rolls/{roll}/sheet", sheet, full, (400, "server")),
            ("rolls", {**FILM, **loaded}, locked, (400, "server")),
            ("stock/99/load", loaded, None, (409, "conflict")),
        ):
            with self.subTest(path=path, answer=answer), broken or nullcontext():
                response = self.post(path, **data)
                self.assertEqual(
                    (response.status_code, response.json()["reason"]), answer
                )

    @unittest.skipUnless(node_available(), "Node is not installed")
    def test_the_browser_reports_a_failed_save_once(self):
        out = subprocess.run(
            [NODE, "-e", BROWSER, *(str(STATIC / f) for f in ("api.js", "sheet.js"))],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        def failed(reason):
            values = dict(event="save_failed", operation="import", reason=reason)
            return [values]

        self.assertEqual(
            json.loads(out),
            {
                "saved": [],
                "validation": failed("validation"),
                "fields": failed("validation"),
                "server": failed("server"),
                "crash": failed("server"),
                "conflict": failed("conflict"),
                "network": failed("network"),
                "no canvas": failed("browser"),
                "too large": [dict(event="sheet_prepared", outcome="too_large")],
                "analytics off": [],
            },
        )


STATIC = ROOT / "src" / "roll" / "web" / "static"
# Runs the page's own scripts with a fake server and canvas, and prints what they reported.
BROWSER = """
const vm = require('vm'), fs = require('fs');
const answer = (status, body) => () => Promise.resolve(new Response(body, { status }));
const code = (status, reason) => answer(status, JSON.stringify({ detail: 'SECRET', reason }));
const blob = (size) => ({ toBlob: (done) => done(size && new Blob([new Uint8Array(size)])) });
const cases = {
  saved: [answer(200, '{}')],
  validation: [code(400, 'validation')],
  fields: [answer(422, '{"detail": []}')],
  server: [code(400, 'server')],
  crash: [answer(502, '<html>')],
  conflict: [code(409, 'conflict')],
  network: [() => Promise.reject(new TypeError('Failed to fetch'))],
  'no canvas': [answer(200, '{}'), blob(0)],
  'too large': [answer(200, '{}'), blob(16 * 2 ** 20)],
  'analytics off': [code(400, 'server'), blob(1), null],
};
(async () => {
  const reported = {};
  for (const [name, [server, canvas = blob(1), analytics = 'on']] of Object.entries(cases)) {
    const sent = (reported[name] = []);
    const page = vm.createContext({
      analytics, canvas, URL,
      document: { currentScript: { src: 'http://roll/sheet.js' } },
      FileReader: class { readAsDataURL() { this.result = 'data:,eA=='; this.onload(); } },
      fetch: (url, options) => url === '/api/usage' ? (sent.push(JSON.parse(options.body)), Promise.resolve()) : server(),
    });
    for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, 'utf8'), page);
    const save = "saving('import', async () => api('import', { image: await sheetData(canvas) }))";
    const failed = await vm.runInContext(save, page).then(() => false, () => true);
    if (failed === (name === 'saved')) throw Error(name + ': the page must still see the error');
  }
  console.log(JSON.stringify(reported));
})();
"""


class PrivacyTests(AnalyticsCase):
    def test_nothing_a_user_typed_or_is_leaves_the_server(self):
        self.client.headers.update(
            {"User-Agent": "SECRET-agent", "X-Forwarded-For": "203.0.113.77"}
        )
        user = self.user("SECRET-name", 987654321)
        with closing(accounts.connect(self.data)) as conn:
            conn.execute("UPDATE users SET username = 'SECRET-username'")
        self.assertEqual(self.post("analytics", allow=True).status_code, 200)

        film = dict(film="SECRET-film", film_iso=918273645, film_format="120")
        sheet = dict(image=encoded(jpeg()))
        text = dict(comment="SECRET-note", loaded_at="2019-08-07")
        self.post(
            "cameras",
            name="SECRET-camera",
            interchangeable=True,
            mount="SECRET-mount",
            new=True,
        )
        self.post(
            "lenses",
            name="SECRET-lens",
            focal="918273645",
            aperture="9.7",
            mount="SECRET-mount",
        )
        self.post(
            "lenses/1",
            name="SECRET-lens-2",
            focal="918273645",
            aperture="9.7",
            mount="SECRET-other",
            comment="SECRET-note",
        )
        lens = self.client.get("/api/stock").json()["equipment"]["lenses"][0]["label"]
        self.post(
            "adapters",
            lens_mount="SECRET-a",
            camera_mount="SECRET-b",
            name="SECRET-adapter",
        )
        self.post("stock", **film, quantity=1, comment="SECRET-note")
        item = self.client.get("/api/stock").json()["stock"][0]["id"]
        self.post(f"stock/{item}", comment="SECRET-changed")
        made = self.post(
            f"stock/{item}/load",
            camera="SECRET-camera-2",
            loaded_at="2019-08-07",
            lenses=[lens],
        )
        roll = made.json()["id"]
        self.post(
            "rolls",
            **film,
            **text,
            camera="SECRET-camera",
            name="SECRET-roll",
            lenses=[lens],
        )
        self.post(f"rolls/{roll}", **text, name="SECRET-roll", keywords=["SECRET-tag"],
                  features=["SECRET-feature"], original_source="SECRET-source")  # fmt: skip
        self.post(f"tags/{roll}", value="SECRET-tag-2")
        self.post(f"rolls/{roll}/sheet", **sheet)
        imported = self.post("import", **film, **sheet, name="SECRET-folder", loaded_at="2019-08-07",
                             camera="SECRET-camera", tags="SECRET-tag-3")  # fmt: skip
        self.client.get("/api/rolls?q=SECRET-query")
        self.post("usage", event="archive_searched", tool="search", found=True)
        self.post("usage", event="save_failed", operation="import", reason="server")
        self.post("usage", event="settings_menu_opened")

        self.sdk.flush(5)
        self.assertEqual(
            {e["event"] for e in self.stub.events},
            set(analytics.EVENTS) - {"signed_in", "sheet_prepared", "section_opened"},
        )
        wire = "\n".join(headers + body for headers, body in self.stub.requests)
        for value in (
            "SECRET", "918273645", "2019-08-07", "203.0.113.77", "987654321", PUBLIC,
            user.id, user.created_at, roll, imported.json()["id"], sheet["image"][:40],
            self.client.cookies["__Host-roll_session"], str(self.data),
        ):  # fmt: skip
            with self.subTest(value=value[:20]):
                self.assertNotIn(value, wire)

    def test_only_listed_properties_leave_and_geoip_is_off(self):
        self.user(allow=True)
        self.post("rolls", **FILM, camera="M6", loaded_at="2025-06-02")
        [event] = self.sent()
        self.assertEqual(
            set(event["properties"]),
            analytics.EVENTS["roll_created"]
            | {"$lib", "$lib_version", "$is_server", "$geoip_disable", "$set"},
        )
        self.assertIs(event["properties"]["$geoip_disable"], True)
        self.assertEqual(event["properties"]["$set"], {"rolls_total": 1})
        self.sdk.capture(
            "visit_started",
            distinct_id="x",
            properties={"note": "no", "$ip": "1.2.3.4"},
        )
        self.sdk.capture("$pageview", distinct_id="x")
        [event] = self.sent()
        self.assertNotIn("note", event["properties"])
        self.assertNotIn("$ip", event["properties"])


class OutageTests(AnalyticsCase):
    def check(self):
        """Roll answers as usual, and stopping it waits for PostHog only briefly."""
        prepare(self.data, self.settings)
        app = create_app(self.data, 8000, self.settings)
        with TestClient(app, base_url=PUBLIC) as self.client:
            sign_in(self.data, self.client, self.settings)
            self.post("analytics", allow=True)
            started = time.monotonic()
            for _ in range(10):
                answer = self.post("stock", **FILM, quantity=1)
                self.assertEqual(answer.status_code, 200)
            self.assertLess(time.monotonic() - started, 2)
            stopping = time.monotonic()
        self.assertLess(time.monotonic() - stopping, 5)

    def test_posthog_answers_with_an_error(self):
        self.stub.status = 500
        self.check()
        self.assertTrue(self.stub.requests)

    def test_posthog_does_not_answer(self):
        self.stub.hang = threading.Event()
        self.addCleanup(self.stub.hang.set)
        self.check()

    def test_posthog_cannot_be_reached(self):
        self.stub.shutdown()
        self.stub.server_close()
        self.check()

    def test_a_normal_stop_sends_what_is_queued(self):
        self.check()
        names = [e["event"] for e in self.stub.events]
        self.assertEqual(
            names, ["analytics_started", "visit_started"] + ["film_stocked"] * 10
        )


if __name__ == "__main__":
    unittest.main()
