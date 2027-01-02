"""Add roll: Load into camera and Import scans, for new film and film from the Fridge."""

import json
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from playwright.sync_api import expect

from roll.app.workspace import equipment, rolls, server_catalog, stock
from roll.app.workspace.lock import ArchiveBusy
from tests import test_browser, test_server
from tests.test_server import encoded, jpeg

FILM = dict(film="Gold", film_iso=200, film_format="35mm")
LABEL = "Gold · ISO 200 · 35mm"
DATE = "2025-06-02"


class ApiTests(test_server.ServerCase):
    def setUp(self):
        super().setUp()
        self.item = stock.add(self.conn, ("Gold", (200, 200), "35mm"), 3, "Expired").id

    def quantity(self):
        return sum(item.quantity for item in stock.items(self.conn))

    def state(self):
        folder = server_catalog.folder(self.root)
        sheets = {p.name: p.read_bytes() for p in folder.glob("*")}
        return rolls.list_all(self.conn), stock.items(self.conn), sheets

    def take(self, **data):
        values = dict(image=encoded(jpeg()), camera="F3", loaded_at=DATE)
        return self.post(f"stock/{self.item}/import", **(values | data))

    def add_sheet(self, roll, data=None, **seen):
        shown = {k: getattr(roll, k) for k in ("status", "loaded_at", "film", "camera")}
        return self.post(
            f"rolls/{roll.id}/sheet",
            image=encoded(data or jpeg()),
            seen=shown | seen,
        )

    def test_a_film_of_the_stock_becomes_an_archived_roll(self):
        made = self.take(name="Kyoto", tags="city").json()
        roll = rolls.get(self.conn, made["id"])
        self.assertEqual(
            (roll.status, roll.film, roll.camera, roll.name, roll.comment, roll.keywords),
            ("archived", LABEL, "F3", "Kyoto", "Expired", ["CITY"]),
        )  # fmt: skip
        self.assertEqual(self.served(roll.id), jpeg())
        self.assertEqual(self.quantity(), 2)
        self.assertIsNone(
            rolls.get(self.conn, self.take(keep_comment=False).json()["id"]).comment
        )
        self.take()
        self.assertEqual(stock.items(self.conn), [])
        self.assertEqual(self.take().status_code, 409)

    def test_other_ways_to_add_a_roll_leave_the_stock(self):
        self.assertEqual(self.new_roll().status_code, 200)
        answer = self.post("rolls", **FILM, camera="F3", loaded_at=DATE)
        self.assertEqual(answer.json()["status"], "loaded")
        self.assertEqual(self.quantity(), 3)

    def test_a_failure_takes_nothing_and_leaves_no_roll(self):
        before = self.state()
        full = OSError(28, "No space left on device")
        for name, data, broken in (
            ("not a JPEG", dict(image=encoded(b"text")), None),
            ("bad date", dict(loaded_at="yesterday"), None),
            ("no camera", dict(camera=" "), None),
            ("disk full", {}, patch.object(server_catalog, "NamedTemporaryFile", side_effect=full)),
            ("sheet not placed", {}, patch.object(server_catalog.os, "replace", side_effect=full)),
        ):  # fmt: skip
            with self.subTest(name):
                if broken:
                    with broken:
                        answer = self.take(**data)
                else:
                    answer = self.take(**data)
                self.assertEqual(answer.status_code, 400)
                self.assertEqual(self.state(), before)

    def test_a_failed_film_is_not_offered_for_import(self):
        self.item = stock.fail(self.conn, self.item, "Torn").id
        before = self.state()
        self.assertEqual(self.take().status_code, 409)
        self.assertEqual(self.state(), before)

    def requests(self):
        common = dict(camera="F3", loaded_at=DATE)
        sheet = dict(image=encoded(jpeg()))
        return (
            ("rolls", FILM | common),
            (f"stock/{self.item}/load", common),
            ("import", FILM | common | sheet),
            (f"stock/{self.item}/import", common | sheet),
        )

    def test_the_same_request_makes_one_roll(self):
        for path, data in self.requests():
            with self.subTest(path):
                request = str(uuid.uuid4())
                first = self.post(path, **data, request_id=request)
                self.assertEqual(first.status_code, 200)
                saved = self.state()
                again = self.post(path, **data, request_id=request)
                self.assertEqual((again.status_code, again.json()), (200, first.json()))
                self.assertEqual(self.state(), saved)
                # Changed since in Edit roll: still the same roll, as it is now.
                self.post(f"rolls/{first.json()['id']}", name="Trip")
                again = self.post(path, **data, request_id=request)
                self.assertEqual(again.json()["name"], "Trip")

    def test_the_same_id_with_other_data_is_refused(self):
        second = stock.add(self.conn, ("Gold", (200, 200), "35mm"), 5, "Fresh").id
        for path, data in self.requests():
            request = str(uuid.uuid4())
            made = self.post(path, **data, request_id=request).json()["id"]
            saved = self.state()
            others = [
                (path, data | dict(camera="M6")),
                (path, data | dict(loaded_at="2025-06-03")),
                (path, data | dict(lenses=["Helios"])),
            ]
            if path.startswith("stock"):  # the same form for another film
                others.append((path.replace(f"/{self.item}/", f"/{second}/"), data))
            if "image" in data:
                others.append((path, data | dict(image=encoded(jpeg("blue")))))
                others.append((path, data | dict(tags="city")))
                # The same form for a film of the Fridge and for a new one.
                other = "import" if path != "import" else f"stock/{self.item}/import"
                others.append((other, FILM | data))
            for address, body in others:
                with self.subTest(path, address=address):
                    answer = self.post(address, **body, request_id=request)
                    self.assertEqual(answer.status_code, 409)
                    self.assertEqual(answer.json()["reason"], "conflict")
                    self.assertEqual(answer.json()["saved"], made)
                    self.assertEqual(self.state(), saved)

    def test_requests_at_the_same_time(self):
        def together(ids):
            with ThreadPoolExecutor(len(ids)) as pool:
                return list(pool.map(lambda request: self.take(request_id=request), ids))  # fmt: skip

        answers = together([str(uuid.uuid4())] * 6)
        self.assertEqual({a.status_code for a in answers}, {200})
        self.assertEqual(len({a.json()["id"] for a in answers}), 1)
        self.assertEqual((len(rolls.list_all(self.conn)), self.quantity()), (1, 2))
        # Six people's worth of requests for the last two films.
        answers = together([str(uuid.uuid4()) for _ in range(6)])
        self.assertEqual(
            sorted(a.status_code for a in answers), [200, 200, 409, 409, 409, 409]
        )
        self.assertEqual((len(rolls.list_all(self.conn)), self.quantity()), (3, 0))
        self.assertEqual(len(self.sheet_files()), 3)

    def fail_last_step(self):
        real = os.replace

        def replace(src, dst):
            if str(src).endswith(server_catalog.PENDING):
                raise OSError("disk full")
            real(src, dst)

        return patch.object(server_catalog.os, "replace", replace)

    def test_a_repeat_finishes_a_sheet_that_waits_for_its_last_step(self):
        request = str(uuid.uuid4())
        with self.fail_last_step():
            self.assertEqual(self.take(request_id=request).status_code, 400)
        made = self.take(request_id=request).json()
        self.assertTrue(made["sheet"])
        self.assertEqual(self.sheet_files(), [f"{made['id']}.jpg"])
        self.assertEqual(self.quantity(), 2)

        roll = rolls.create(self.conn, film=LABEL, camera="F3", loaded_at=DATE)
        with self.fail_last_step():
            self.assertEqual(self.add_sheet(roll).status_code, 400)
        self.assertTrue(self.add_sheet(roll).json()["sheet"])
        self.assertEqual(len(self.sheet_files()), 2)

    def test_scans_for_a_roll_keep_its_id_and_metadata(self):
        equipment.ensure_lens(self.conn, "Helios", "58", "2", "M42", new=True)
        lens = equipment.lenses(self.conn)[0]["label"]
        for status in ("loaded", "processing"):
            with self.subTest(status):
                roll = rolls.create(
                    self.conn, film=LABEL, camera="F3", loaded_at=DATE, status=status, name="Kyoto",
                    comment="Box 3", lenses=[lens], keywords=["city"], original_source="Lab",
                )  # fmt: skip
                count = len(rolls.list_all(self.conn))
                self.assertEqual(self.add_sheet(roll).json()["id"], roll.id)
                saved = rolls.get(self.conn, roll.id)
                changed = {
                    name
                    for name, value in vars(roll).items()
                    if value != getattr(saved, name)
                }
                self.assertEqual(changed - {"updated_at"}, {"status"})
                self.assertEqual(saved.status, "archived")
                self.assertEqual(len(rolls.list_all(self.conn)), count)
                self.assertEqual(self.quantity(), 3)
                # The answer was lost: the same sheet again is not an error.
                self.assertEqual(self.add_sheet(roll).json()["status"], "archived")

    def test_scans_for_a_roll_with_the_longest_names(self):
        film = dict(film="G" * 512, film_iso=200, film_format="35mm")
        made = self.post("rolls", **film, camera="F" * 512, loaded_at=DATE).json()
        answer = self.add_sheet(rolls.get(self.conn, made["id"]))
        self.assertEqual(answer.status_code, 200, answer.text)

    def test_a_roll_changed_meanwhile_takes_no_sheet(self):
        changes = (
            lambda roll: rolls.set_status(self.conn, roll.id, "failed"),
            lambda roll: rolls.update(self.conn, roll.id, camera="M6"),
            lambda roll: self.add_sheet(roll, jpeg("blue")),
        )
        for number, change in enumerate(changes):
            with self.subTest(number):
                roll = rolls.create(self.conn, film=LABEL, camera="F3", loaded_at=DATE)
                change(roll)
                before = self.state()
                answer = self.add_sheet(roll)
                self.assertEqual(answer.status_code, 409)
                self.assertEqual(answer.json()["reason"], "conflict")
                self.assertEqual(self.state(), before)


class ServerPageTests(test_browser.ServerUploadCase):
    def setUp(self):
        super().setUp()
        self.load = self.page.get_by_role("button", name="Load into camera")

    def open(self, item):
        self.page.goto(self.url, wait_until="networkidle")
        self.page.locator("#add-menu summary").click()
        self.page.locator("#add-menu").get_by_role("link", name=item).click()
        expect(self.page.locator("h1:visible")).to_have_text(item)

    def way(self, name):
        return self.page.locator(".source:visible").get_by_label(name)

    def films(self):
        return self.page.locator(".films:visible")

    def pick(self, text):
        self.films().locator("li button", has_text=text).click()
        expect(self.films().get_by_role("button", name="Change film")).to_be_focused()

    def only_roll(self):
        (roll,) = rolls.list_all(self.conn)
        return roll

    def opened(self, status):
        expect(self.page.locator("#detail .status summary")).to_have_text(status)

    def test_load_a_film_from_the_fridge(self):
        stock.add(self.conn, "Gold", 2, "Expired")
        stock.add(self.conn, "Torn film", 1, failed=True)
        self.roll(film="In use")
        self.open("Load into camera")
        expect(self.way("Choose from Fridge")).to_be_checked()
        expect(self.films().locator("li")).to_have_count(1)
        expect(self.load).to_be_hidden()
        self.pick("Gold")
        expect(self.page.locator("#manual [name=film]")).to_be_hidden()
        self.page.locator("#manual [name=camera]").fill("M6")
        self.load.click()
        self.opened("In camera")
        roll = next(r for r in rolls.list_all(self.conn) if r.camera == "M6")
        self.assertEqual(
            (roll.status, roll.film, roll.comment), ("loaded", "Gold", "Expired")
        )
        self.assertEqual(stock.available(self.conn)[0].quantity, 1)

    def test_load_a_new_film_with_an_empty_fridge(self):
        self.open("Load into camera")
        expect(self.way("New film")).to_be_checked()
        self.way("Choose from Fridge").check()
        expect(self.films()).to_contain_text("No film in the Fridge")
        expect(self.load).to_be_hidden()
        self.way("New film").check()
        form = self.page.locator("#manual")
        for name, value in dict(film="Gold", film_iso="200", camera="F3").items():
            form.locator(f"[name={name}]").fill(value)
        form.locator("[name=film_format]").select_option("35mm")
        self.load.click()
        self.opened("In camera")
        roll = self.only_roll()
        self.assertEqual((roll.status, roll.film), ("loaded", LABEL))
        self.assertEqual(stock.items(self.conn), [])

    def test_import_into_a_roll_of_the_fridge(self):
        for status, group in (("loaded", "In camera"), ("processing", "Processing")):
            with self.subTest(status):
                roll = self.roll(status=status, comment="Box 3")
                self.roll(status="failed", name="Spoiled")
                self.open("Import scans")
                expect(self.way("New roll")).to_be_checked()
                self.select("Select folder", self.folder)
                self.way("Choose from Fridge").check()
                expect(self.films().locator("h3")).to_have_text([group])
                expect(self.films()).not_to_contain_text("Spoiled")
                expect(self.confirm).to_be_hidden()
                expect(self.page.locator("#choose-film")).to_have_text(
                    "Choose the film these scans are from."
                )
                self.pick("Kyoto")
                expect(self.page.locator("#confirm dl")).to_contain_text("Box 3")
                expect(self.field("camera")).to_be_hidden()
                self.confirm.click()
                self.opened("Archived")
                expect(self.page.locator("#detail .viewer img")).to_be_visible()
                saved = rolls.get(self.conn, roll)
                self.assertEqual(
                    (saved.status, saved.name, saved.camera, saved.comment),
                    ("archived", "Kyoto", "F3", "Box 3"),
                )
                self.conn.execute("DELETE FROM rolls")

    def test_a_replaced_contact_sheet_is_shown_at_once(self):
        roll = self.roll(status="processing")
        small = jpeg()
        server_catalog.store(
            self.conn, self.archive, small, lambda c: rolls.get(c, roll)
        )
        image = self.page.locator("#detail .viewer img")
        width = "image => image.complete && image.naturalWidth"
        self.page.goto(self.url + "#" + roll)
        expect(image).to_be_visible()
        old = image.evaluate(width)
        self.page.locator("header").get_by_role("link", name="Archive").click()
        self.page.locator("#add-menu summary").click()
        self.page.locator("#add-menu").get_by_role("link", name="Import scans").click()
        self.way("Choose from Fridge").check()
        self.pick("Kyoto")
        self.select("Select folder", self.folder)
        expect(self.page.locator("#confirm .step")).to_contain_text("replaces its")
        self.confirm.click()
        self.opened("Archived")
        self.page.wait_for_function(
            "old => { const i = document.querySelector('#detail .viewer img');"
            " return i.complete && i.naturalWidth > old; }",
            arg=old,
            timeout=5000,
        )

    def test_an_imported_roll_comes_first_among_those_of_its_day(self):
        self.roll(status="archived", name="Older", film="Portra", loaded_at=DATE)
        self.open("Import scans")
        self.select("Select folder", self.folder)
        self.describe()
        self.field("loaded_at").fill(DATE)
        self.confirm.click()
        self.opened("Archived")
        self.page.locator("header").get_by_role("link", name="Archive").click()
        names = self.page.locator("#results .grid h2")
        expect(names).to_have_text(["kyoto", "Older"])

    def test_import_a_film_from_the_stock(self):
        stock.add(self.conn, LABEL, 2, "Expired")
        self.open("Import scans")
        self.way("Choose from Fridge").check()
        expect(self.films().locator("h3")).to_have_text(["Available film"])
        self.pick("2 in the Fridge · Expired")
        self.select("Select folder", self.folder)
        expect(self.page.locator("#confirm .step")).to_contain_text("one film of 2")
        expect(self.field("film")).to_be_hidden()
        self.field("camera").fill("F3")
        self.field("tags").fill("city")
        self.field("keep_comment").uncheck()
        self.confirm.click()
        self.check_imported("kyoto")
        self.assertIsNone(self.only_roll().comment)
        self.assertEqual(stock.available(self.conn)[0].quantity, 1)

    def test_an_empty_fridge_says_what_to_do(self):
        self.open("Import scans")
        self.way("Choose from Fridge").check()
        expect(self.films()).to_contain_text("Choose New roll to import these scans")

    def test_a_film_used_meanwhile_keeps_scans_and_fields(self):
        first = stock.add(self.conn, LABEL, 1, "First").id
        stock.add(self.conn, LABEL, 1, "Second")
        self.open("Import scans")
        self.way("Choose from Fridge").check()
        self.pick("First")
        self.select("Select folder", self.folder)
        self.field("camera").fill("F3")
        self.field("tags").fill("city")
        stock.take(self.conn, first)  # another tab
        self.confirm.click()
        expect(self.page.locator("#notice")).to_contain_text("Nothing was saved")
        expect(self.films().locator("li")).to_have_count(1)
        expect(self.confirm).to_be_hidden()
        self.assertEqual(rolls.list_all(self.conn), [])
        self.pick("Second")
        expect(self.picked).to_have_text("3 scans · kyoto")
        self.confirm.click()
        self.check_imported("kyoto")
        self.assertEqual(stock.items(self.conn), [])

    def test_a_roll_changed_meanwhile_is_shown_as_it_is(self):
        roll = self.roll(status="processing")
        self.open("Import scans")
        self.way("Choose from Fridge").check()
        self.pick("Kyoto")
        self.select("Select folder", self.folder)
        rolls.update(self.conn, roll, camera="M6")  # another tab
        self.confirm.click()
        expect(self.page.locator("#notice")).to_contain_text("changed meanwhile")
        expect(self.page.locator("#confirm dl")).to_contain_text("M6")
        self.assertEqual(rolls.get(self.conn, roll).status, "processing")
        rolls.set_status(self.conn, roll, "archived")
        self.confirm.click()
        expect(self.page.locator("#notice")).to_contain_text("it is Archived now")
        expect(self.films()).to_contain_text("Nothing in the Fridge yet")
        expect(self.picked).to_have_text("3 scans · kyoto")
        self.assertFalse(server_catalog.sheet_file(self.archive, roll).exists())

    def test_a_page_left_early_stays_closed(self):
        errors = []
        self.page.on("pageerror", errors.append)
        self.open("Import scans")
        self.select("Select folder", self.folder)
        expect(self.confirm).to_be_visible()
        # Typing queues a frame; the page is left before it is drawn.
        self.page.evaluate(
            """() => new Promise((done) => {
              const field = document.querySelector('#confirm [name=camera]');
              field.dispatchEvent(new Event('input', { bubbles: true }));
              location.hash = 'new';
              window.dispatchEvent(new Event('hashchange'));
              location.hash = 'add';
              window.dispatchEvent(new Event('hashchange'));
              requestAnimationFrame(() => setTimeout(done, 50));
            })"""
        )
        self.assertEqual(errors, [])
        expect(self.page.locator("h1:visible")).to_have_text("Import scans")
        expect(self.page.locator("#manual")).to_be_hidden()

    def lose_answer(self, path):
        """The server gets the next request to path, the page gets no answer."""

        def handle(route):
            route.fetch()
            route.abort()

        self.page.route("**/api/" + path, handle, times=1)

    def test_a_lost_answer_and_the_same_form_again(self):
        stock.add(self.conn, LABEL, 3)
        for change in (None, "M6"):
            with self.subTest(change=change):
                self.open("Import scans")
                self.way("Choose from Fridge").check()
                self.pick("Gold")
                self.select("Select folder", self.folder)
                self.field("camera").fill("F3")
                self.field("tags").fill("city")
                self.lose_answer("stock/*/import")
                left = stock.available(self.conn)[0].quantity
                self.confirm.click()
                expect(self.page.locator("#notice")).not_to_be_empty()
                if change:
                    self.field("camera").fill(change)
                self.confirm.click()
                self.check_imported("kyoto")
                notice = self.page.locator("#notice")
                if change:
                    expect(notice).to_contain_text("without your last changes")
                else:
                    expect(notice).to_be_empty()
                self.assertEqual(stock.available(self.conn)[0].quantity, left - 1)
                self.conn.execute("DELETE FROM roll_keywords")
                self.conn.execute("DELETE FROM rolls")

    def test_a_lost_answer_of_the_form_in_the_fridge(self):
        stock.add(self.conn, LABEL, 3)
        self.page.goto(self.url + "#fridge", wait_until="networkidle")
        card = self.page.locator("#positions")
        card.locator("[data-act=load]").click()
        card.locator("form:visible [name=camera]").fill("F3")
        self.lose_answer("stock/*/load")
        for _ in range(2):
            card.locator("form:visible .primary").click()
        self.opened("In camera")
        self.assertEqual(self.only_roll().camera, "F3")
        self.assertEqual(stock.available(self.conn)[0].quantity, 2)

    def test_the_start_of_each_way_is_counted_once(self):
        stock.add(self.conn, LABEL, 3)
        said = []
        self.page.on(
            "request",
            lambda r: r.url.endswith("/usage") and said.append(json.loads(r.post_data)),
        )
        self.page.goto(self.url, wait_until="networkidle")
        self.page.evaluate("() => { analytics = 'on'; }")
        self.page.evaluate("() => { location.hash = 'new'; }")
        self.pick("Gold")
        self.way("New film").check()
        self.page.evaluate("() => { location.hash = 'add'; }")
        self.way("Choose from Fridge").check()
        self.pick("Gold")
        self.assertEqual([e["section"] for e in said], ["load", "new", "import"])

    def test_a_phone_and_the_keyboard(self):
        self.page = self.open_page(
            viewport={"width": 360, "height": 740}, has_touch=True, is_mobile=True
        )
        self.area = self.page.locator(".upload:visible")
        self.confirm = self.page.get_by_role("button", name="Save to archive")
        name = "A very long name of a trip to Kyoto in the rain"
        self.roll(status="processing", name=name, film=LABEL)
        self.roll(name="Other")
        stock.add(
            self.conn, LABEL, 2, "Expired in 2022, kept in the door of the fridge"
        )
        for item in ("Load into camera", "Import scans"):
            with self.subTest(item):
                self.open(item)
                self.way("Choose from Fridge").tap()
                targets = self.page.locator(".source label, .films button")
                for target in targets.all():
                    box = target.bounding_box()
                    self.assertGreaterEqual(box["height"], 44)
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 360)
        self.films().locator("li button").first.focus()
        self.page.keyboard.press("Tab")  # past In camera, to Processing
        self.page.keyboard.press("Enter")
        expect(self.films()).to_contain_text(name)
        self.select("Select files", self.files("10.jpg", "2.jpeg"))
        width = self.page.evaluate("document.querySelector('main').scrollWidth")
        self.assertLessEqual(width, 360)
        self.confirm.tap()
        self.opened("Archived")


class LocalPageTests(test_browser.UploadCase):
    def test_a_busy_archive_keeps_the_form(self):
        self.page.goto(self.url + "#add")
        self.choose("Enter folder path")
        self.area.locator("[name=path]").fill(str(self.folder))
        self.area.get_by_role("button", name="Use folder").click()
        values = self.describe()
        busy = ArchiveBusy("Another task holds the archive.")
        with patch("roll.web.server.import_roll", side_effect=busy):
            self.confirm.click()
            expect(self.page.locator("#notice")).to_contain_text("Nothing was saved")
        self.check_described(values)
        self.confirm.click()
        self.check_imported("kyoto")

    def test_import_offers_no_fridge_but_loading_does(self):
        stock.add(self.conn, "Gold", 1)
        self.page.goto(self.url + "#add", wait_until="networkidle")
        expect(self.page.locator(".upload:visible")).to_be_visible()
        expect(self.page.get_by_text("Choose from Fridge")).to_have_count(0)
        self.page.goto(self.url + "#new")
        self.page.locator(".films li button").click()
        self.page.locator("#manual [name=camera]").fill("F3")
        self.page.locator("#manual .primary").click()
        expect(self.page.locator("#detail .status summary")).to_have_text("In camera")
        self.assertEqual(stock.items(self.conn), [])


if __name__ == "__main__":
    unittest.main()
