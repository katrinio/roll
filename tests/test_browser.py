"""The status control in a real browser: the installed Chrome, driven by Playwright."""

import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from playwright.sync_api import Error, expect, sync_playwright

from roll.app.workspace import archive_db, db, rolls, stock
from roll.web.server import create_app
from tests.support import scan

STAGES = ["Available", "Loaded", "Processing", "Archived"]


class BrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        try:
            cls.browser = playwright.chromium.launch(channel="chrome")
        except Error as exc:
            if os.environ.get("CI"):
                raise RuntimeError("CI must have Chrome for the browser tests") from exc
            raise unittest.SkipTest("Chrome is not installed") from exc
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name).resolve() / "archive"
        self.archive.mkdir()
        archive_db.create_archive(self.archive)
        self.conn = db.connect(self.archive)
        self.addCleanup(self.conn.close)
        listener = socket.create_server(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/"
        server = uvicorn.Server(
            uvicorn.Config(create_app(self.archive, port), log_level="error")
        )
        thread = threading.Thread(target=server.run, args=([listener],))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 10
        while not server.started:
            self.assertLess(time.monotonic(), deadline, "the server did not start")
            time.sleep(0.01)
        self.page = self.open_page()

    def open_page(self, **options):
        context = self.browser.new_context(**options)
        self.addCleanup(context.close)
        context.set_default_timeout(5000)
        page = context.new_page()
        crashes = []
        page.on("pageerror", crashes.append)
        self.addCleanup(lambda: self.assertEqual(crashes, []))
        return page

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
            (self.roll(), "Loaded", ["Processing", "Failed"]),
            (
                self.roll(status="processing"),
                "Processing",
                ["Loaded", "Archived", "Failed"],
            ),
            (self.roll(status="archived"), "Archived", ["Processing", "Failed"]),
            (self.failed("processing"), "Failed", ["Processing"]),
            (
                self.roll(status="failed"),
                "Failed",
                ["Loaded", "Processing", "Archived"],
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
        expect(self.page.get_by_text("it is processing now")).to_be_visible()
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


class SectionTests(BrowserCase):
    def fridge(self):
        # The page asks for the shelf twice; the second answer would replace an open menu.
        self.page.goto(self.url + "#fridge", wait_until="networkidle")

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
        shelf.locator(".status summary").click()
        shelf.locator("[data-to=failed]").click()
        shelf.get_by_label("What happened?").fill("Dropped")
        shelf.get_by_role("button", name="Mark as failed").click()
        expect(failed).to_contain_text("Dropped")
        expect(shelf.locator(".count")).to_have_text("×2")
        failed.locator(".status summary").click()
        failed.locator("[data-to=available]").click()
        expect(failed.locator("li")).to_have_count(0)
        expect(shelf.locator(".count")).to_have_text("×3")

    def test_loading_from_the_status_asks_for_the_camera(self):
        stock.add(self.conn, "Gold", 1)
        self.fridge()
        shelf = self.page.locator("#positions")
        shelf.locator(".status summary").click()
        shelf.locator("[data-to=loaded]").click()
        form = shelf.locator("form:visible")
        form.locator("[name=camera]").fill("F3")
        form.locator("button.primary").click()
        expect(self.page.locator(".status summary").first).to_have_text("Loaded")
        (roll,) = rolls.list_all(self.conn)
        self.assertEqual((roll.status, roll.camera), ("loaded", "F3"))


if __name__ == "__main__":
    unittest.main()
