"""The forms that the other files do not send: each is filled in completely and saved."""

import unittest
from functools import partial
from unittest.mock import patch

from playwright.sync_api import expect

from roll.app.workspace import equipment, rolls, stock
from tests.ui import test_browser


class EquipmentFormTests(test_browser.BrowserCase):
    def setUp(self):
        super().setUp()
        self.page.goto(self.url + "#equipment", wait_until="networkidle")

    def add(self, kind, **fields):
        self.page.get_by_role("button", name=f"Add {kind}").first.click()
        form = self.page.locator(f"#{kind}-add")
        self.fill(form, fields)
        form.locator(".primary").click()
        expect(form).to_be_hidden()

    def fill(self, form, fields):
        for name, value in fields.items():
            field = form.locator(f"[name={name}]")
            if isinstance(value, bool):
                field.set_checked(value)
            elif name == "mount_choice":
                field.select_option(value)
            else:
                field.fill(value)

    def lens(self):
        (lens,) = equipment.lenses(self.conn)
        names = "name", "focal", "aperture", "mount", "macro", "comment"
        return tuple(lens[name] for name in names)

    def cameras(self):
        return {
            camera["name"]: (camera["interchangeable"], camera["mount"])
            for camera in equipment.cameras(self.conn)
        }

    def delete(self, scope):
        self.page.once("dialog", lambda dialog: dialog.accept())
        scope.get_by_role("button", name="Delete").click()

    def test_cameras(self):
        cards = self.page.locator("#camera-list > li")
        self.add("camera", name="Trip 35")
        self.add("camera", name="F3", interchangeable=True, mount_choice="other", mount="Nikon F")  # fmt: skip
        self.add("camera", name="FM2", interchangeable=True, mount_choice="mount:Nikon F")  # fmt: skip
        self.add("camera", name="KM", interchangeable=True)
        self.add("camera", name="K1000", interchangeable=True, mount_choice="camera:KM")
        expect(cards).to_have_count(5)
        shared = (True, "KM mount")
        saved = {"F3": (True, "Nikon F"), "FM2": (True, "Nikon F"), "K1000": shared}
        self.assertEqual(self.cameras(), saved | {"KM": shared, "Trip 35": (False, None)})  # fmt: skip

        card = cards.filter(has=self.page.locator("h2[title='Trip 35']"))
        for fields, expected in (
            (dict(interchangeable=True, mount_choice="mount:Nikon F"), saved["F3"]),
            (dict(interchangeable=False), (False, None)),
        ):
            with self.subTest(fields):
                card.locator("summary").click()
                card.get_by_role("button", name="Edit camera").click()
                self.fill(card.locator("form"), fields)
                card.get_by_role("button", name="Save").click()
                expect(card.locator("form")).to_be_hidden()
                self.assertEqual(self.cameras()["Trip 35"], expected)
        card.locator("summary").click()
        card.get_by_role("button", name="Edit camera").click()
        self.delete(card)
        expect(cards).to_have_count(4)

    def test_lenses(self):
        self.add("camera", name="FM2", interchangeable=True)
        self.add("lens", name="Nikkor", focal="50", aperture="1.4", macro=True, mount_choice="camera:FM2", comment="Old")  # fmt: skip
        mount = "FM2 mount"
        self.assertEqual(self.lens(), ("Nikkor", "50mm", "f/1.4", mount, True, "Old"))
        about = self.page.locator("#lens-about")
        edit = about.get_by_role("button", name="Edit lens")
        self.page.locator("#lens-list a", has_text="Nikkor").click()
        for fields, expected in (
            (
                dict(name="Nikkor AI", focal="35-70", aperture="3.5-4.5", macro=False, mount_choice="other", mount="Nikon F", comment="New"),
                ("Nikkor AI", "35-70mm", "f/3.5-4.5", "Nikon F", False, "New"),
            ),
            (
                dict(mount_choice=f"mount:{mount}"),
                ("Nikkor AI", "35-70mm", "f/3.5-4.5", mount, False, "New"),
            ),
        ):  # fmt: skip
            with self.subTest(fields):
                about.locator("summary").click()
                edit.click()
                self.fill(about.locator("form"), fields)
                about.get_by_role("button", name="Save").click()
                expect(about.locator("form")).to_be_hidden()
                self.assertEqual(self.lens(), expected)
        about.locator("summary").click()
        edit.click()
        self.delete(about)
        expect(self.page.locator("#lens-list")).to_contain_text("No lenses yet")

    def test_adapters(self):
        self.add("adapter", lens_mount="M42", camera_mount="Nikon F", name="Ring")
        (adapter,) = equipment.adapters(self.conn)
        found = adapter["name"], adapter["lens_mount"], adapter["camera_mount"]
        self.assertEqual(found, ("Ring", "M42", "Nikon F"))
        card = self.page.locator("#adapter-list > li")
        card.locator("summary").click()
        self.delete(card)
        expect(card).to_contain_text("No adapters yet")


class RollFormTests(test_browser.BrowserCase):
    def test_every_field_of_a_roll(self):
        equipment.ensure_lens(self.conn, "Nikkor", "50", "1.4", "")
        roll = self.roll(keywords=["city"], features=["expired"])
        self.show(roll)
        self.page.get_by_role("button", name="Edit roll").click()
        form = self.page.locator("#detail .edit")
        # A camera typed into a roll has no lens type: the form asks once.
        form.get_by_role("button", name="Interchangeable").click()
        form.get_by_label("Nikkor").check()
        self.assertTrue(equipment.cameras(self.conn)[0]["interchangeable"])
        plain = dict(
            name="Nara",
            loaded_at="2025-07-03",
            comment="Rain",
            original_source="Binder 2",
            original_status="cut",
            digital_copy="NAS",
        )
        other = dict(film="Portra", film_iso="400", keywords="city, night", features="", exposure_index="200")  # fmt: skip
        for name, value in (plain | other).items():
            form.locator(f"[name={name}]").fill(value)
        form.locator("[name=film_format]").select_option("120")
        form.get_by_role("button", name="Save roll").click()
        expect(self.page.locator("#detail h1")).to_have_text("Nara")
        saved = rolls.get(self.conn, roll)
        self.assertEqual({name: getattr(saved, name) for name in plain}, plain)
        self.assertEqual(
            (saved.film, saved.exposure_index, saved.keywords, saved.features, saved.lenses),
            ("Portra · ISO 400 · 120", 200, ["CITY", "NIGHT"], [], ["Nikkor · 50mm · f/1.4"]),
        )  # fmt: skip

    def test_tags_and_delete(self):
        roll = self.roll()
        self.show(roll)
        tags = self.page.locator("#detail .tags button")
        self.page.get_by_label("New tag").fill("city")
        self.page.get_by_role("button", name="Add tag").click()
        expect(tags).to_have_text(["CITY ×"])
        tags.click()
        expect(tags).to_have_count(0)
        self.assertEqual(rolls.get(self.conn, roll).keywords, [])
        self.page.get_by_role("button", name="Edit roll").click()
        self.page.once("dialog", lambda dialog: dialog.accept())
        self.page.get_by_role("button", name="Delete roll").click()
        expect(self.page.locator("#fridge")).to_be_visible()
        self.assertEqual(rolls.list_all(self.conn), [])


class StockFormTests(test_browser.FridgeCase):
    def test_a_note_and_one_more_film(self):
        self.fridge()
        self.page.locator("#add-film").click()
        form = self.page.locator("#stock-add")
        for name, value in dict(film="Gold", film_iso="200", quantity="2", comment="Old").items():  # fmt: skip
            form.locator(f"[name={name}]").fill(value)
        form.locator("[name=film_format]").select_option("35mm")
        form.locator(".primary").click()
        card = self.page.locator("#positions .card")
        card.get_by_role("button", name="Add one").click()
        expect(card.locator(".count")).to_have_text("×3")
        (item,) = stock.items(self.conn)
        self.assertEqual((item.quantity, item.comment), (3, "Old"))


class ConsentTests(test_browser.ServerUploadCase):
    def make_app(self, port):
        analytics = dict(
            owner_id=2, posthog_key="phc_test"
        )  # the user is not the owner
        settings = partial(test_browser.server_settings, **analytics)
        for change in (
            patch.object(test_browser, "server_settings", settings),
            patch("roll.web.analytics.Posthog"),  # nothing leaves this computer
        ):
            self.posthog = change.start()
            self.addCleanup(change.stop)
        return super().make_app(port)

    def test_the_answer_and_what_the_page_reports_after_it(self):
        self.roll(status="archived", keywords=["city"])
        self.page.goto(self.url)
        self.page.get_by_role("button", name="Allow").click()
        usage = self.page.locator("#usage button")
        expect(usage).to_have_text("on")
        filters = self.page.locator("#filters [name=keywords]")
        for event, act in (
            ("archive_searched", lambda: filters.select_option("CITY")),
            ("archive_searched", lambda: self.page.select_option("#group", "film")),
            ("settings_menu_opened", self.page.locator("#settings-menu summary").click),
            ("section_opened", lambda: self.page.click("nav a[href='#fridge']")),
        ):
            with self.subTest(event), self.page.expect_response("**/api/usage"):
                act()
            sent = self.posthog.return_value.capture.call_args
            self.assertEqual(sent.args, (event,))
        usage.click()
        self.page.get_by_role("button", name="No thanks").click()
        expect(usage).to_have_text("off")


if __name__ == "__main__":
    unittest.main()
