"""The pages for the ISO range of a film and the exposure index (EI) of a roll."""

import unittest

from playwright.sync_api import expect

from roll.app.workspace import films, rolls, stock
from tests.integration.test_iso_and_ei import METROPOLIS, RANGE
from tests.ui import test_browser


class PageTests(test_browser.FridgeCase):
    def stocked(self, *film, quantity=2):
        return stock.add(self.conn, films.pick(self.conn, *film), quantity)

    def test_a_range_is_checked_saved_and_suggested(self):
        self.fridge()
        self.page.locator("#add-film").click()
        form = self.page.locator("#stock-add")
        form.locator("[name=film]").fill(METROPOLIS)
        iso = form.locator("[name=film_iso]")
        expect(iso).to_have_count(1)
        form.locator("[name=film_format]").select_option("35mm")
        for text in ("400-100", "0", "100-", "1.5", "fast"):
            iso.fill(text)
            form.locator(".primary").click()
            message = iso.evaluate("(field) => field.validationMessage")
            self.assertIn("range from low to high", message)
        self.assertEqual(films.items(self.conn), [])
        iso.fill(" 100-400 ")
        form.locator(".primary").click()
        card = self.page.locator("#positions .card")
        expect(card.locator("h2")).to_have_text(METROPOLIS)
        expect(card.locator(".technical")).to_have_text("ISO 100–400 · 35mm")
        self.page.reload()
        expect(card.locator(".technical")).to_have_text("ISO 100–400 · 35mm")
        self.page.locator("#add-film").click()
        form.locator("[name=film]").fill(RANGE.replace("–", "-").lower())
        expect(iso).to_be_hidden()  # a saved film
        form.locator(".primary").click()
        expect(card.locator(".count")).to_have_text("×2")

    def test_ei_from_the_card_to_the_roll_page(self):
        self.stocked(METROPOLIS, "100-400", "35mm")
        self.fridge()
        shelf = self.page.locator("#positions")
        details = self.page.locator("#detail dl")
        for value in ("", "200"):
            self.fridge()
            shelf.get_by_role("button", name="Load into camera").click()
            form = shelf.locator("form:visible")
            form.locator("[name=camera]").fill("F3")
            expect(form.get_by_label("Exposure index (EI)")).to_have_value("")
            form.get_by_label("Exposure index (EI)").fill(value)
            form.locator("button.primary").click()
            expect(details).to_contain_text(RANGE)
            expect(details.get_by_text("EI", exact=True)).to_have_count(
                int(bool(value))
            )
        edit = self.page.locator("#detail .edit")
        for value in ("800", ""):
            self.page.get_by_role("button", name="Edit roll").click()
            edit.get_by_label("Exposure index (EI)").fill(value)
            edit.get_by_role("button", name="Save roll").click()
            expect(details.get_by_text("EI", exact=True)).to_have_count(
                int(bool(value))
            )
            self.page.reload()
            expect(details).to_contain_text(RANGE)
            expect(details.get_by_text("800", exact=True)).to_have_count(
                int(bool(value))
            )

    def test_the_editor_of_the_fridge(self):
        self.stocked("Metropolis", "100-400", "35mm")
        old = self.roll(film="Metropolis 100-400", exposure_index=200)
        self.fridge()
        editor = self.page.get_by_role("dialog")
        card = self.page.locator("#loaded .card")
        card.get_by_role("button", name="Edit").click()
        ei = editor.get_by_label("Exposure index (EI)")
        expect(ei).to_have_value("200")
        ei.fill("400")
        editor.get_by_label("Film name").fill("Metropolis")
        editor.get_by_label("ISO").fill("100-400")
        editor.get_by_label("Format").select_option("35mm")
        # Another film has this name, range and format: Roll says so and asks.
        asked = []
        self.page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        editor.get_by_role("button", name="Save").click()
        expect(editor.get_by_role("button", name="Save")).to_be_enabled()  # answered
        self.assertIn(
            "Metropolis · ISO 100–400 · 35mm” is already a saved film", asked[0]
        )
        self.assertEqual(rolls.get(self.conn, old).film, "Metropolis 100-400")
        self.assertEqual(rolls.get(self.conn, old).exposure_index, 200)
        expect(ei).to_have_value("400")  # what was typed stays
        self.page.once("dialog", lambda d: d.accept())
        editor.get_by_role("button", name="Save").click()
        expect(card).to_contain_text("Metropolis · ISO 100–400 · 35mm")
        roll = rolls.get(self.conn, old)
        self.assertEqual((roll.film, roll.exposure_index), ("Metropolis · ISO 100–400 · 35mm", 400))  # fmt: skip
        # The same range typed with a hyphen is no change.
        self.page.locator("#positions").get_by_role("button", name="Edit").click()
        editor.get_by_label("ISO").fill("100-400")
        expect(editor.locator(".scope")).to_be_hidden()

    def test_all_uses_join_a_saved_film_after_a_second_question(self):
        self.stocked("Metropolis", "100-400", "35mm")
        stock.add(self.conn, "Metropolis 100-400", 2)
        self.roll(film="Metropolis 100-400")
        self.fridge()
        card = self.page.locator("#positions .card", has_text="Metropolis 100-400")
        card.get_by_role("button", name="Edit").click()
        editor = self.page.get_by_role("dialog")
        editor.get_by_label("Film name").fill("Metropolis")
        editor.get_by_label("ISO").fill("100-400")
        editor.get_by_label("Format").select_option("35mm")
        editor.get_by_label("Apply film changes to").select_option("all")
        asked = []
        self.page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
        editor.get_by_role("button", name="Save").click()
        expect(self.page.locator("#positions .card")).to_have_count(1)
        self.assertEqual(len(asked), 2)
        self.assertIn("1 stock position and 1 roll (0 archived) will join it", asked[1])
        self.assertEqual(films.labels(self.conn), ["Metropolis · ISO 100–400 · 35mm"])


class ImportPageTests(test_browser.ServerUploadCase):
    def test_the_sheet_and_the_roll_get_the_same_label(self):
        self.page.goto(self.url + "#add")
        self.select("Select folder", self.folder)
        self.describe()
        for name, value in dict(film=METROPOLIS, film_iso="100-400", exposure_index="200").items():  # fmt: skip
            self.field(name).fill(value)
        self.assertEqual(self.page.evaluate("filmLabel(confirmForm)"), RANGE)
        self.confirm.click()
        self.page.wait_for_selector("#detail h1")
        (roll,) = rolls.list_all(self.conn)
        self.assertEqual((roll.film, roll.exposure_index), (RANGE, 200))


if __name__ == "__main__":
    unittest.main()
