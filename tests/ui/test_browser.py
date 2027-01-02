"""The pages in a real browser: the installed Chrome, driven by Playwright."""

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from playwright.sync_api import Error, expect, sync_playwright

from roll.app.workspace import accounts, archive_db, db, films, rolls, stock
from roll.web import auth
from roll.web.server import create_app, prepare
from tests.support import ROOT, scan, server_settings, sign_in

STAGES = ["Available", "In camera", "Processing", "Archived"]


class BrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        try:
            cls.browser = playwright.chromium.launch(channel="chrome")
        except Error as exc:
            raise unittest.SkipTest("Chrome is not installed") from exc
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.pages, self.crashes, self.refused = [], [], []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/"
        app = self.make_app(port)
        self.conn = db.connect(self.archive)
        self.addCleanup(self.conn.close)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, args=([listener],))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 10
        while not server.started:
            self.assertLess(time.monotonic(), deadline, "the server did not start")
            time.sleep(0.01)
        self.page = self.open_page()

    def make_app(self, port):
        self.archive = self.base / "archive"
        self.archive.mkdir()
        archive_db.create_archive(self.archive)
        return create_app(self.archive, port)

    def open_page(self, **options):
        context = self.browser.new_context(**options)
        self.addCleanup(context.close)
        context.set_default_timeout(5000)
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        self.pages.append(page)
        page.on("pageerror", self.crashes.append)
        page.on("response", lambda r: r.status == 422 and self.refused.append(r.url))
        return page

    def tearDown(self):
        self.assertEqual(self.crashes, [])
        self.assertEqual(self.refused, [], "a form and its request model differ")

    def doCleanups(self):
        try:
            # None in a fixture, which calls keep_pages itself.
            if self._outcome and not self._outcome.success:  # in a cleanup always True
                self.keep_pages(self.id())
        finally:
            done = super().doCleanups()
        return done

    def keep_pages(self, name):
        """After a failure leave screenshots and traces in test-results/, which CI uploads."""
        folder = ROOT / "test-results" / name
        for number, page in enumerate(self.pages, 1):
            page.screenshot(path=folder / f"{number}.png", full_page=True)
            page.context.tracing.stop(path=folder / f"{number}.zip")

    def roll(self, **values):
        defaults = dict(film="Gold", camera="F3", loaded_at="2025-06-02", name="Kyoto")
        return rolls.create(self.conn, **(defaults | values)).id

    def failed(self, stage, comment=None):
        roll = self.roll(status=stage)
        rolls.set_status(self.conn, roll, "failed", failed_comment=comment)
        return roll

    def show(self, roll):
        """Open the page of a roll and give its closed status control."""
        self.page.goto(self.url + "#" + roll)
        return self.page.locator("#detail .status")

    def saved(self, roll):
        found = rolls.get(self.conn, roll)
        return found.status, found.failed_from, found.failed_comment


class RollStatusTests(BrowserCase):
    def test_the_current_status_and_only_the_moves_allowed(self):
        cases = [
            (self.roll(), "In camera", ["Processing", "Failed"]),
            (
                self.roll(status="processing"),
                "Processing",
                ["In camera", "Archived", "Failed"],
            ),
            (self.roll(status="archived"), "Archived", ["Processing", "Failed"]),
            (self.failed("processing"), "Failed", ["Processing"]),
            (
                self.roll(status="failed"),
                "Failed",
                ["In camera", "Processing", "Archived"],
            ),
        ]
        for roll, current, moves in cases:
            with self.subTest(current=current, moves=moves):
                status = self.show(roll)
                summary = status.locator("summary")
                expect(summary).to_have_text(current)
                summary.click()
                expect(status.locator("[aria-current=step]")).to_contain_text(current)
                stages = status.locator(".stage")
                expect(stages).to_have_count(5)
                enabled = [
                    name
                    for index, name in enumerate([*STAGES, "Failed"])
                    if stages.nth(index).is_enabled()
                ]
                self.assertEqual(enabled, moves)

    def test_the_keyboard_alone_moves_a_roll(self):
        roll = self.roll()
        status = self.show(roll)
        summary = status.locator("summary")
        summary.focus()
        press = self.page.keyboard.press
        press("Enter")
        expect(status.locator("ol")).to_be_visible()
        press("Tab")
        press("Escape")
        expect(status.locator("ol")).to_be_hidden()
        expect(summary).to_be_focused()
        press("Enter")
        press("Tab")
        expect(status.locator("[data-to=processing]")).to_be_focused()
        press("Enter")
        expect(summary).to_have_text("Processing")
        expect(summary).to_be_focused()
        self.assertEqual(self.saved(roll), ("processing", None, None))

    def test_a_failure_with_a_comment_and_the_way_back(self):
        roll = self.roll(status="processing", comment="Box 3")
        status = self.show(roll)
        summary, reason = (
            status.locator("summary"),
            status.get_by_label("What happened?"),
        )
        summary.click()
        status.locator("[data-to=failed]").click()
        expect(reason).to_be_focused()
        status.get_by_role("button", name="Cancel").click()
        expect(reason).to_be_hidden()
        self.assertEqual(self.saved(roll), ("processing", None, None))

        status.locator("[data-to=failed]").click()
        reason.fill("<b>Light leak</b>")
        reason.press("Enter")
        expect(summary).to_have_text("Failed")
        self.assertEqual(
            self.saved(roll), ("failed", "processing", "<b>Light leak</b>")
        )
        summary.click()
        expect(status.locator(".why")).to_contain_text("<b>Light leak</b>")
        self.page.reload()
        summary.click()
        status.locator("[data-to=processing]").click()
        expect(summary).to_have_text("Processing")
        self.assertEqual(self.saved(roll), ("processing", None, None))
        self.assertEqual(rolls.get(self.conn, roll).comment, "Box 3")

    def test_a_failure_without_a_comment(self):
        roll = self.roll()
        status = self.show(roll)
        status.locator("summary").click()
        status.locator("[data-to=failed]").click()
        status.get_by_role("button", name="Mark as failed").click()
        expect(status.locator("summary")).to_have_text("Failed")
        self.assertEqual(self.saved(roll), ("failed", "loaded", None))
        status.locator("summary").click()
        expect(status.locator(".why")).to_have_count(0)

    def test_an_old_failed_roll_goes_to_the_stage_the_user_picks(self):
        roll = self.roll(status="failed")
        status = self.show(roll)
        status.locator("summary").click()
        expect(status.locator(".fail")).to_contain_text("previous stage unknown")
        expect(status.get_by_text("Restore here")).to_have_count(3)
        status.locator("[data-to=archived]").click()
        expect(status.locator("summary")).to_have_text("Archived")
        self.assertEqual(self.saved(roll), ("archived", None, None))

    def test_a_status_changed_elsewhere_is_shown_and_the_comment_kept(self):
        roll = self.roll()
        status = self.show(roll)
        status.locator("summary").click()
        status.locator("[data-to=failed]").click()
        reason = status.get_by_label("What happened?")
        reason.fill("Light leak")
        rolls.set_status(self.conn, roll, "processing")  # another tab or the CLI
        reason.press("Enter")
        expect(status.locator("summary")).to_have_text("Processing")
        expect(self.page.get_by_text("it is Processing now")).to_be_visible()
        expect(reason).to_have_value("Light leak")
        self.assertEqual(self.saved(roll), ("processing", None, None))
        reason.press("Enter")
        expect(status.locator("summary")).to_have_text("Failed")
        self.assertEqual(self.saved(roll), ("failed", "processing", "Light leak"))

    def test_an_incomplete_sheet_can_be_built_again(self):
        roll = self.roll(status="processing", scans_dir="2025/06-02")
        scan(self.archive / "2025/06-02/01.jpg")
        broken = self.archive / "2025/06-02/02.jpg"
        broken.write_bytes(b"truncated")
        status = self.show(roll)
        build = self.page.get_by_role("button", name="contact sheet")
        build.click()
        expect(self.page.get_by_text("no complete contact sheet")).to_be_visible()
        expect(status.locator("summary")).to_have_text("Processing")
        scan(broken)
        build.click()
        expect(status.locator("summary")).to_have_text("Archived")
        self.assertEqual(self.saved(roll), ("archived", None, None))

    def test_touch_on_a_360_px_screen(self):
        self.page = self.open_page(
            viewport={"width": 360, "height": 740}, has_touch=True, is_mobile=True
        )
        roll = self.roll(status="processing", name="A long name of a trip to Kyoto")
        status = self.show(roll)
        status.locator("summary").tap()
        status.locator("[data-to=failed]").tap()
        boxes = [status.locator("> div").bounding_box()]
        targets = status.locator("summary, .stage:visible, form input, form button")
        for target in targets.all():
            boxes.append(target.bounding_box())
            self.assertGreaterEqual(boxes[-1]["height"], 44, target.inner_text())
        for box in boxes:
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], 360)
        self.assertLessEqual(
            self.page.evaluate("document.documentElement.scrollWidth"), 360
        )
        status.get_by_role("button", name="Cancel").tap()
        status.locator("[data-to=archived]").tap()
        expect(status.locator("summary")).to_have_text("Archived")
        self.assertEqual(self.saved(roll), ("archived", None, None))


class FridgeCase(BrowserCase):
    def fridge(self):
        # The page asks for the shelf twice; the second answer would replace an open menu.
        self.page.goto(self.url + "#fridge", wait_until="networkidle")


class SectionTests(FridgeCase):
    def test_each_roll_is_listed_under_its_status(self):
        for status in ("loaded", "processing", "archived", "failed"):
            self.roll(
                status=status, name=f"A {status} roll", scans_dir=f"2025/{status}"
            )
            scan(self.archive / f"2025/{status}/contact-sheet.jpg")
        self.fridge()
        for status in ("loaded", "processing", "failed"):
            expect(self.page.locator(f"#{status} > li")).to_have_count(1)
            expect(self.page.locator(f"#{status}")).to_contain_text(f"A {status} roll")
        expect(self.page.locator("#fridge")).not_to_contain_text("A archived roll")
        self.page.goto(self.url)
        expect(self.page.locator("#results .entry")).to_have_count(1)
        expect(self.page.locator("#results")).to_contain_text("A archived roll")

    def test_stock_fails_one_film_at_a_time_and_comes_back(self):
        stock.add(self.conn, "Gold", 3, "Expired")
        self.fridge()
        shelf, failed = (
            self.page.locator("#positions"),
            self.page.locator("#failed-stock"),
        )
        shelf.get_by_role("button", name="Edit Gold").click()
        editor = self.page.get_by_role("dialog")
        editor.get_by_role("button", name="Mark as failed").click()
        editor.get_by_label("What happened?").fill("Dropped")
        editor.get_by_role("button", name="Mark as failed").click()
        expect(failed).to_contain_text("Dropped")
        expect(shelf.locator(".count")).to_have_text("×2")
        self.page.once("dialog", lambda dialog: dialog.accept())
        failed.get_by_role("button", name="Restore one film").click()
        expect(failed.locator("li")).to_have_count(0)
        expect(shelf.locator(".count")).to_have_text("×3")

    def test_loading_from_the_card_asks_for_the_camera(self):
        stock.add(self.conn, "Gold", 1)
        self.fridge()
        shelf = self.page.locator("#positions")
        shelf.get_by_role("button", name="Load into camera").click()
        form = shelf.locator("form:visible")
        form.locator("[name=camera]").fill("F3")
        form.locator("button.primary").click()
        expect(self.page.locator("#detail .status summary")).to_have_text("In camera")
        (roll,) = rolls.list_all(self.conn)
        self.assertEqual((roll.status, roll.camera), ("loaded", "F3"))


LONG_FILM = "Kodak Professional Ektachrome E100 Daylight Reversal Film"
LONG_CAMERA = "Voigtländer Bessamatic CS with the replaced light meter"
# What is wrong with the cards: a part over another one, outside its card, or cut.
CARD_FAULTS = """() => [...document.querySelectorAll('#fridge .card')].flatMap((card) => {
  const faults = [], name = card.querySelector('h2').textContent, edge = card.getBoundingClientRect();
  const parts = [...card.querySelectorAll(
    'h2, .count, .card-head time, .technical, .step, .status summary, .card-actions > button, .card-actions summary')];
  parts.forEach((part, i) => {
    const a = part.getBoundingClientRect(), what = `${name}: ${part.className || part.tagName}`;
    if (a.left < edge.left || a.right > edge.right || a.bottom > edge.bottom) faults.push(what + ' is outside');
    if (part.tagName !== 'SUMMARY' && part.scrollWidth > part.clientWidth + 1) faults.push(what + ' is too wide');
    for (const other of parts.slice(i + 1)) {
      if (part.contains(other)) continue;
      const b = other.getBoundingClientRect();
      if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom)
        faults.push(`${what} is over ${other.className || other.tagName}`);
    }
  });
  const title = card.querySelector('h2');
  if (title.scrollHeight > title.clientHeight + 2) faults.push(name + ' is cut');
  return faults;
})"""


class FridgeCardTests(FridgeCase):
    def film(self, name, iso, format):
        return films.pick(self.conn, name, iso, format)

    def card(self, section, name):
        return self.page.locator(f"#{section} .card").filter(
            has=self.page.get_by_role("heading", name=name, exact=True)
        )

    def fill(self):
        """Every section, with short and long values and with nothing optional."""
        long_film = self.film(LONG_FILM, 100, "4×5")
        stock.add(self.conn, self.film("HP5", "100-400", "120"), 1)
        stock.add(self.conn, long_film, 12, "Freezer, second shelf")
        stock.add(self.conn, self.film("Gold 200", 200, "35mm"), 104)
        stock.add(self.conn, "Unmarked", 3, "n" * 200)
        stock.add(self.conn, self.film("Delta", 3200, "120"), 1, None, True)
        stock.add(self.conn, LONG_FILM, 2, "Old box", True, "Fogged at the airport")
        self.roll(name=None)
        for status in ("loaded", "processing", "archived", "failed"):
            self.roll(
                status=status,
                name="Evening walks along the northern embankment",
                camera=LONG_CAMERA,
                film=f"{LONG_FILM} · ISO 100 · 4×5",
                lenses=["RICOH C · 35-70mm · f/3.5-4.5"],
            )

    def test_film_has_its_name_in_the_title_and_the_details_below(self):
        gold = self.film("Gold", 200, "35mm")
        stock.add(self.conn, gold, 2, "For the trip")
        stock.add(self.conn, gold, 1, "For the trip", True, "Dropped")
        self.roll(film="Gold · ISO 200 · 35mm", status="processing")
        self.fridge()
        for section, count, steps in (
            ("positions", "×2", ["For the trip"]),
            ("failed-stock", "×1", ["For the trip", "Never loaded · Dropped"]),
            ("film-stats", "1", None),
        ):
            with self.subTest(section):
                card = self.card(section, "Gold")
                expect(card.locator(".technical")).to_have_text("ISO 200 · 35mm")
                expect(card.locator(".count")).to_have_text(count)
                if steps:
                    expect(card.locator(".step")).to_have_text(steps)

    def test_only_the_missing_detail_is_not_set(self):
        for name, iso, format in (
            ("Neither", None, None),
            ("No format", (400, 400), None),
            ("No ISO", None, "120"),
        ):
            # Forms ask for both; only an older archive or an import lacks one.
            self.conn.execute(
                "INSERT INTO films (name, key, iso_min, iso_max, format) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, films.key(name, iso, format), *(iso or (None, None)), format),
            )
            stock.add(self.conn, films.label(name, iso, format), 1)
        self.fridge()
        for name, details in (
            ("Neither", "ISO not set · Format not set"),
            ("No format", "ISO 400 · Format not set"),
            ("No ISO", "ISO not set · 120"),
        ):
            with self.subTest(name):
                technical = self.card("positions", name).locator(".technical")
                expect(technical).to_have_text(details)

    def test_edit_and_delete_are_in_one_dialog(self):
        stock.add(self.conn, self.film("Gold", 200, "35mm"), 3)
        self.fridge()
        editor = self.page.get_by_role("dialog")
        self.card("positions", "Gold").get_by_role("button", name="Edit").click()
        editor.get_by_label("Film name").fill("Gold 200")
        editor.get_by_label("Quantity").fill("2")
        editor.get_by_role("button", name="Save").click()
        card = self.card("positions", "Gold 200")
        expect(card.locator(".count")).to_have_text("×2")
        card.get_by_role("button", name="Edit").click()
        editor.get_by_role("button", name="Delete").click()
        editor.get_by_role("button", name="Back").click()
        expect(editor.get_by_label("Film name")).to_have_value("Gold 200")
        editor.get_by_role("button", name="Delete").click()
        editor.get_by_role("button", name="Delete").click()
        expect(card.locator(".count")).to_have_text("×1")

    def test_nothing_overlaps_or_is_cut_at_any_width(self):
        self.fill()
        for width in (320, 390, 768, 1440):
            with self.subTest(width):
                self.page.set_viewport_size(dict(width=width, height=900))
                self.fridge()
                expect(self.page.locator("#fridge .card")).to_have_count(11)
                self.assertEqual(self.page.evaluate(CARD_FAULTS), [])

    def test_cards_of_a_row_keep_their_actions_on_one_line(self):
        self.fill()
        self.page.set_viewport_size(dict(width=1440, height=900))
        self.fridge()
        for part in (".card", "[data-act=edit]", "[data-act=load]"):
            with self.subTest(part):
                bottoms = self.page.locator("#positions").evaluate(
                    """(list, part) => [...list.querySelectorAll(part)]
                      .map((n) => Math.round(n.getBoundingClientRect().bottom))""",
                    part,
                )
                self.assertEqual(len(set(bottoms)), 1, bottoms)


class UploadCase(BrowserCase):
    def setUp(self):
        super().setUp()
        self.folder = self.base / "kyoto"
        for name in ("10.jpg", "2.jpeg", "1.tif"):
            scan(self.folder / name)
        self.area = self.page.locator(".upload:visible")
        self.picked = self.area.locator(".picked")
        self.problem = self.area.locator(".problem")
        self.confirm = self.page.get_by_role("button", name="Save to archive")

    def choose(self, item):
        self.area.locator("summary").click()
        self.area.get_by_role("button", name=item).click()

    def field(self, name):
        return self.page.locator(f"#confirm [name={name}]")

    def describe(self):
        """Fill in everything the folder does not tell."""
        values = dict(
            loaded_at="2025-06-02",
            film="Gold",
            film_iso="200",
            camera="F3",
            tags="city",
        )
        for name, value in values.items():
            self.field(name).fill(value)
        self.field("film_format").select_option("35mm")
        return values

    def check_described(self, values):
        for name, value in values.items():
            expect(self.field(name)).to_have_value(value)
        expect(self.field("film_format")).to_have_value("35mm")

    def check_imported(self, name, title=None):
        expect(self.page.locator("#detail h1")).to_have_text(title or name)
        (roll,) = rolls.list_all(self.conn)
        self.assertEqual(
            (roll.name, roll.status, roll.film, roll.camera, roll.keywords),
            (name, "archived", "Gold · ISO 200 · 35mm", "F3", ["CITY"]),
        )


class LocalUploadTests(UploadCase):
    def test_import_by_the_picker_and_by_a_path(self):
        other = self.base / "nara"
        scan(other / "1.png", "blue")
        self.page.goto(self.url + "#add")
        expect(self.area).to_contain_text("JPEG · PNG · TIFF")
        with patch("roll.web.server.pick_folder", return_value=str(self.folder)):
            self.choose("Select folder")
            expect(self.picked).to_have_text("3 scans · kyoto")
        values = self.describe()

        with self.subTest("a cancelled picker keeps the folder"):
            refused = ValueError("No folder selected.")
            with patch("roll.web.server.pick_folder", side_effect=refused):
                self.choose("Select folder")
                expect(self.problem).to_have_text(
                    "No folder selected. Still using the previous selection: 3 scans."
                )
            expect(self.picked).to_have_text("3 scans · kyoto")
            expect(self.confirm).to_be_enabled()
        with self.subTest("another folder keeps what was typed"):
            self.choose("Enter folder path")
            path = self.area.get_by_label("Folder path")
            expect(path).to_be_focused()
            path.fill(str(other))
            checks = []
            self.page.on("request", lambda r: checks.append(r.url))
            # A second Enter meanwhile must not start another check.
            path.evaluate("i => (i.form.requestSubmit(), i.form.requestSubmit())")
            expect(self.picked).to_have_text("1 scan · nara")
            self.assertEqual(checks.count(self.url + "api/preview"), 1)
            expect(self.problem).to_be_empty()
            expect(self.field("name")).to_have_value("nara")
            self.check_described(values)
        with self.subTest("a folder without scans keeps the one before"):
            (self.base / "empty").mkdir()
            self.choose("Enter folder path")
            path.fill(str(self.base / "empty"))
            path.press("Enter")
            expect(self.problem).to_contain_text("No JPEG, PNG or TIFF scans")
            expect(self.problem).to_contain_text("previous selection: 1 scan.")
        with self.subTest("without a date and a name"):
            self.page.clock.set_fixed_time("2027-01-05T12:00:00")
            self.field("name").fill("")
            self.field("loaded_at").fill("")
            self.confirm.click()
            self.check_imported(None, title="2027-01-05")
            self.assertTrue((self.archive / "2027/01-05/1.png").is_file())

    def test_add_scans_to_a_roll_after_their_count(self):
        roll = self.roll()
        self.show(roll)
        self.page.get_by_role("button", name="Add scans").click()
        add = self.page.locator("#detail .attach > form .primary")
        expect(add).to_be_disabled()
        self.choose("Enter folder path")
        self.area.get_by_label("Folder path").fill(str(self.folder))
        self.area.get_by_role("button", name="Use folder").click()
        expect(self.picked).to_have_text("3 scans · kyoto")
        self.assertIsNone(rolls.get(self.conn, roll).scans_dir)
        add.click()
        expect(self.page.locator("#detail .status summary")).to_have_text("Archived")
        self.assertEqual(rolls.get(self.conn, roll).scans_dir, "2025/06-02")


class ServerUploadCase(UploadCase):
    def make_app(self, port):
        data = self.base / "data"
        data.mkdir()
        settings = server_settings(public_url=f"http://127.0.0.1:{port}")
        prepare(data, settings)
        with httpx.Client() as client:
            user = sign_in(data, client, settings)
            self.session = client.cookies[settings.session_cookie]
        self.archive = accounts.archive(data, user, False)
        return create_app(data, port, settings)

    def open_page(self, **options):
        page = super().open_page(**options)
        cookie = dict(name=auth.SESSION, value=self.session, url=self.url)
        page.context.add_cookies([cookie])
        return page

    def select(self, item, files):
        with self.page.expect_file_chooser() as chooser:
            self.choose(item)
        chooser.value.set_files(files)

    def files(self, *names):
        return [self.folder / name for name in names]


class ServerUploadTests(ServerUploadCase):
    def test_both_ways_import_the_same_sheet_and_upload_nothing_else(self):
        bodies = []
        self.page.on(
            "request",
            lambda r: r.method == "POST" and bodies.append((r.url, r.post_data_json)),
        )
        sheets = []
        for item, files, name in (
            ("Select folder", self.folder, "kyoto"),
            ("Select files", self.files("10.jpg", "1.tif", "2.jpeg"), ""),
        ):
            with self.subTest(item):
                self.page.goto(self.url + "#add")
                expect(self.area).to_contain_text(
                    "Original scans stay on your device. Only the contact sheet is uploaded."
                )
                self.select(item, files)
                expect(self.picked).to_have_text("3 scans" + (name and " · kyoto"))
                expect(self.field("name")).to_have_value(name)
                self.describe()
                self.field("name").fill("Trip")
                self.confirm.click()
                self.check_imported("Trip")
                ((url, body),) = bodies
                self.assertEqual(url, self.url + "api/import")
                self.assertEqual(
                    set(body),
                    {"name", "loaded_at", "film", "film_iso", "film_format"}
                    | {"camera", "tags", "lenses", "image", "request_id"}
                    | {"exposure_index"},
                )
                sheets.append(body["image"])
                bodies.clear()
                (roll,) = rolls.list_all(self.conn)
                self.conn.execute("DELETE FROM rolls WHERE id = ?", (roll.id,))
                self.page.goto("about:blank")
        self.assertEqual(sheets[0], sheets[1])  # the same scans in the same order

    def test_another_selection_keeps_what_was_typed(self):
        scan(self.base / "nara/1.jpg")
        self.page.goto(self.url + "#add")
        self.select("Select folder", self.folder)
        expect(self.picked).to_have_text("3 scans · kyoto")
        values = self.describe()
        sample = self.page.locator("#sample")
        before = sample.get_attribute("src")

        with self.subTest("a cancelled choice changes nothing"):
            self.area.locator("input").first.dispatch_event("change")
            expect(self.picked).to_have_text("3 scans · kyoto")
            expect(self.problem).to_be_empty()
            expect(self.confirm).to_be_enabled()
        with self.subTest("the name follows the folder until it is typed"):
            self.select("Select folder", self.base / "nara")
            expect(self.picked).to_have_text("1 scan · nara")
            expect(self.field("name")).to_have_value("nara")
            self.field("name").fill("Trip")
            self.select("Select folder", self.folder)
            expect(self.picked).to_have_text("3 scans · kyoto")
            expect(self.field("name")).to_have_value("Trip")
            self.check_described(values)
        with self.subTest("the same files again"):
            self.select("Select files", self.files("2.jpeg"))
            expect(self.picked).to_have_text("1 scan")
            # A browser reports a choice only if it differs from what the input holds.
            for field in self.area.locator("input").all():
                expect(field).to_have_value("")
        with self.subTest("a failed choice says what is used instead"):
            self.select("Select folder", self.folder)
            expect(self.picked).to_have_text("3 scans · kyoto")
            before = sample.get_attribute("src")
            notes = self.base / "notes.txt"
            notes.write_text("f/8")
            self.select("Select files", notes)
            expect(self.problem).to_have_text(
                "No JPEG or TIFF scans in this selection. "
                "Still using the previous selection: 3 scans."
            )
            expect(self.picked).to_have_text("3 scans · kyoto")
            self.assertEqual(sample.get_attribute("src"), before)
            self.check_described(values)
        self.confirm.click()
        self.check_imported("Trip")

    def test_without_a_date_and_a_name_the_roll_gets_the_date_of_the_import(self):
        self.page.clock.set_fixed_time("2027-01-05T12:00:00")
        self.page.goto(self.url + "#add")
        self.select("Select files", self.files("10.jpg"))
        expect(self.field("name")).to_have_attribute("placeholder", "2027-01-05")
        self.describe()

        def sheet(loaded_at):
            self.field("loaded_at").fill(loaded_at)
            # The sheet is drawn on the next frame.
            return self.page.evaluate(
                """() => new Promise((done) => requestAnimationFrame(() =>
                  requestAnimationFrame(() => done(document.querySelector('#sample').src))))"""
            )

        undated = sheet("")
        self.assertNotEqual(sheet("2025-06-02"), undated)
        self.assertEqual(sheet("2027-01-05"), undated)
        sheet("")
        self.confirm.click()
        self.check_imported(None, title="2027-01-05")
        (roll,) = rolls.list_all(self.conn)
        self.assertEqual(roll.loaded_at, "2027-01-05")

        # The name follows the date once it is corrected.
        self.page.get_by_role("button", name="Edit roll").click()
        form = self.page.locator("#detail .edit")
        form.get_by_label("Date loaded").fill("2015-06-02")
        form.get_by_role("button", name="Save roll").click()
        expect(self.page.locator("#detail h1")).to_have_text("2015-06-02")

    def test_files_that_are_not_scans(self):
        for name in ("notes.txt", "cover.png", ".DS_Store", "contact-sheet.jpg"):
            (self.folder / name).write_bytes(b"x")
        broken = self.folder / "3.jpg"
        broken.write_bytes(b"truncated")
        self.page.goto(self.url + "#add")
        for name, problem in (
            ("notes.txt", "No JPEG or TIFF scans in this selection."),
            ("3.jpg", "No readable scans. Unreadable: 3.jpg"),
        ):
            with self.subTest(name):
                self.select("Select files", self.files(name))
                expect(self.problem).to_have_text(problem)
                expect(self.page.locator("#confirm")).to_be_hidden()
        self.select("Select folder", self.folder)
        expect(self.picked).to_have_text("3 scans · kyoto")
        expect(self.area.locator(".notes").first).to_have_text(
            "Skipped, not JPEG or TIFF: cover.png, notes.txt · Unreadable: 3.jpg"
        )

    def test_a_newer_selection_replaces_the_one_being_read(self):
        # The first scan is read until the test lets it go.
        self.page.add_init_script(
            """const read = createImageBitmap; let first = true;
            window.createImageBitmap = async (...args) => {
              if (first) { first = false; await new Promise((go) => (window.go = go)); }
              return read(...args);
            };"""
        )
        self.page.goto(self.url + "#add")
        self.select("Select files", self.files("10.jpg"))
        expect(self.picked).to_have_text("Reading scan 1 of 1…")
        self.select("Select files", self.files("10.jpg", "2.jpeg"))
        expect(self.picked).to_have_text("2 scans")
        self.page.evaluate("window.go()")
        self.page.wait_for_timeout(200)
        expect(self.picked).to_have_text("2 scans")
        expect(self.problem).to_be_empty()
        expect(self.confirm).to_be_enabled()

    def test_a_roll_page_takes_a_folder_or_files(self):
        for item, files in (
            ("Select folder", self.folder),
            ("Select files", self.files("10.jpg", "2.jpeg")),
        ):
            with self.subTest(item):
                roll = self.roll(status="processing")
                self.page.goto("about:blank")  # a fresh page lists the new roll
                status = self.show(roll)
                self.page.get_by_role("button", name="Add contact sheet").click()
                save = self.page.get_by_role("button", name="Save contact sheet")
                expect(save).to_be_disabled()
                self.select(item, files)
                expect(self.page.locator(".attach-preview")).to_be_visible()
                self.select("Select files", __file__)
                expect(self.problem).to_contain_text("Still using the previous")
                save.click()
                expect(status.locator("summary")).to_have_text("Archived")
                expect(self.page.locator("#detail .viewer img")).to_be_visible()

    def test_a_phone_without_a_folder_picker_offers_files(self):
        self.page = self.open_page(
            viewport={"width": 360, "height": 740}, has_touch=True, is_mobile=True
        )
        self.page.goto(self.url + "#add")
        area = self.area = self.page.locator(".upload:visible")
        # iOS before 18.4 knows the attribute and ignores it.
        area.locator("input").first.evaluate(
            "i => i.removeAttribute('webkitdirectory')"
        )
        for state in ("nothing chosen", "chosen"):
            with self.subTest(state):
                area.locator("summary").tap()
                for target in area.locator("summary, .menu button").all():
                    box = target.bounding_box()
                    self.assertGreaterEqual(box["height"], 44)
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 360)
                with self.page.expect_file_chooser() as chooser:
                    area.get_by_role("button", name="Select folder").tap()
                self.assertTrue(chooser.value.is_multiple())
                chooser.value.set_files(self.files("10.jpg", "2.jpeg"))
                expect(area.locator(".picked")).to_have_text("2 scans")
                box = area.bounding_box()
                self.assertLessEqual(box["x"] + box["width"], 360)
        expect(self.page.locator("#confirm")).to_be_visible()


if __name__ == "__main__":
    unittest.main()
