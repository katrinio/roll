"""The ISO range of a film and the exposure index (EI) of a roll, from storage to the pages."""

import sqlite3
import tomllib
import unittest
from contextlib import closing
from unittest.mock import patch

from playwright.sync_api import expect

from roll.app.archive.selection import select_rolls
from roll.app.workspace import archive_db, db, films, legacy, rolls, stock
from roll.app.workspace.dictionaries import Choices
from roll.helpers.autocomplete import autocomplete_prompt
from tests import test_browser, test_server, test_web
from tests.support import ArchiveCase, scan
from tests.test_cli_flows import CliCase
from tests.test_server import encoded, jpeg

METROPOLIS = "LomoChrome Metropolis"
RANGE = METROPOLIS + " · ISO 100–400 · 35mm"
FILM = dict(film=METROPOLIS, film_iso="100-400", film_format="35mm")
USE = dict(camera="Pentax KM", loaded_at="2025-06-02")
INVALID_ISO = (
    "0", "-100", "0-400", "400-100", "100-", "-400", "100--400", "100-200-400",
    "1.5", "100.5-400", "1e3", "+400", "100—400", "abc", "100 400", "1" * 30,
)  # fmt: skip
INVALID_EI = (0, -200, "200-400", "1.5", "1e3", "abc", "1" * 30)


def bounds(conn):
    return conn.execute(
        "SELECT name, iso_min, iso_max, format FROM films ORDER BY key"
    ).fetchall()


def dump(path):
    with closing(sqlite3.connect(path)) as conn:
        return [*conn.iterdump()]


class FilmTests(ArchiveCase):
    def test_an_iso_is_one_value_or_a_range(self):
        for text, expected, shown in (
            (200, (200, 200), "200"),
            (" 200 ", (200, 200), "200"),
            ("200-200", (200, 200), "200"),
            ("100-400", (100, 400), "100–400"),
            (" 100 – 400 ", (100, 400), "100–400"),
        ):
            with self.subTest(text):
                self.assertEqual(films.parse_iso(text), expected)
                self.assertEqual(films.iso_text(expected), shown)
        for text in (*INVALID_ISO, "", None):
            with self.subTest(text), self.assertRaises(ValueError):
                films.check("Film", text, "35mm")

    def test_bounds_and_format_tell_films_apart(self):
        for iso, format in (
            ("100-400", "35mm"),
            ("100", "35mm"),
            ("400", "35mm"),
            ("100-200", "35mm"),
            ("100-400", "120"),
        ):
            stock.add(self.conn, films.pick(self.conn, METROPOLIS, iso, format), 1)
        self.assertEqual(len(stock.items(self.conn)), 5)
        same = films.pick(self.conn, "lomochrome  metropolis", "100 – 400", "35mm")
        self.assertEqual(stock.add(self.conn, same, 1).quantity, 2)
        fixed = films.pick(self.conn, METROPOLIS, "400-400", "35mm")
        self.assertEqual(stock.add(self.conn, fixed, 1).quantity, 2)
        # The label made by SQL is the one made by Python, and a typed hyphen finds it.
        for film in films.items(self.conn):
            iso = films.parse_iso(film["iso"])
            label = films.label(film["name"], iso, film["format"])
            self.assertEqual(film["label"], label)
            for typed in (label.upper(), label.replace("–", "-")):
                self.assertEqual(films.find(self.conn, typed), film["id"])

    def test_numbers_in_a_name_stay_in_the_name(self):
        for name in ("CineStill 800T", "Metropolis 100-400", "X · ISO 100-400"):
            rolls.create(self.conn, film=name, **USE)
        self.assertEqual(
            {row[:3] for row in bounds(self.conn)},
            {
                ("CineStill 800T", None, None),
                ("Metropolis 100-400", None, None),
                ("X · ISO 100-400", None, None),
            },
        )

    def test_the_database_refuses_half_a_range(self):
        for low, high in ((100, None), (None, 400), (400, 100), (0, 100), (-1, 1)):
            with self.subTest((low, high)), self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(
                    "INSERT INTO films (name, key, iso_min, iso_max) VALUES ('F', 'f', ?, ?)",
                    (low, high),
                )

    def test_a_filter_finds_a_range_typed_with_a_hyphen(self):
        for name, iso in (("T-Max", "100-400"), ("T–Max", "100-400"), ("T-Max", 100)):
            film = films.pick(self.conn, name, iso, "35mm")
            rolls.create(self.conn, film=film, **USE)
        for text, found in (
            ("t-max · iso 100-400 · 35mm", 1),
            ("T-Max · ISO 100–400 · 35mm", 1),
            ("T-Max · ISO 100 · 35mm", 1),
            ("T-Max", 2),  # a dash of the name is not folded
        ):
            with self.subTest(text):
                self.assertEqual(len(select_rolls([self.archive], films=[text])), found)

    def test_a_saved_range_typed_with_a_hyphen_is_not_called_new(self):
        stock.add(self.conn, films.pick(self.conn, *FILM.values()), 1)
        typed = iter([RANGE.replace("–", "-")])  # a second question would fail
        with patch("roll.helpers.autocomplete.prompt", lambda *_, **__: next(typed)):
            self.assertEqual(
                autocomplete_prompt("Film", Choices(self.conn, "films")), RANGE
            )


class ExposureTests(ArchiveCase):
    def test_it_is_optional_and_belongs_to_the_roll(self):
        film = films.pick(self.conn, *FILM.values())
        unset = rolls.create(self.conn, film=film, **USE)
        self.assertIsNone(unset.exposure_index)
        roll = rolls.create(self.conn, film=film, exposure_index=" 50 ", **USE)
        self.assertEqual((roll.exposure_index, roll.film), (50, RANGE))  # out of range
        before = bounds(self.conn)
        roll = rolls.update(self.conn, roll.id, exposure_index=800)
        for status in ("processing", "archived", "failed", "archived"):
            roll = rolls.set_status(self.conn, roll.id, status)
            self.assertEqual(roll.exposure_index, 800)
        for value in INVALID_EI:
            with self.subTest(value), self.assertRaises(ValueError):
                rolls.update(self.conn, roll.id, exposure_index=value)
        self.assertEqual(rolls.get(self.conn, roll.id), roll)
        self.assertIsNone(
            rolls.update(self.conn, roll.id, exposure_index="").exposure_index
        )
        self.assertEqual(bounds(self.conn), before)

    def test_an_invalid_one_takes_no_film(self):
        item = stock.add(self.conn, films.pick(self.conn, *FILM.values()), 2)
        with self.assertRaises(ValueError):
            rolls.load_from_stock(self.conn, item.id, exposure_index=0, **USE)
        self.assertEqual(stock.items(self.conn), [item])
        self.assertEqual(rolls.list_all(self.conn), [])


class UpgradeTests(ArchiveCase):
    """Version 5 to 6."""

    def setUp(self):
        super().setUp()
        self.old = self.root / "old"
        (self.old / ".roll").mkdir(parents=True)
        self.path = db.db_path(self.old)
        with closing(sqlite3.connect(self.path)) as conn:
            for number, sql in db.migrations()[:5]:
                conn.executescript(sql + f"\nPRAGMA user_version = {number};")
            conn.executescript(
                """
                INSERT INTO films (id, name, iso, format, key) VALUES
                    (1, 'Gold', 200, '35mm', 'gold' || char(31) || '200' || char(31) || '35mm'),
                    (2, 'Metropolis 100-400', NULL, NULL,
                     'metropolis 100-400' || char(31) || char(31)),
                    (3, 'CineStill 800T', NULL, '120',
                     'cinestill 800t' || char(31) || char(31) || '120');
                INSERT INTO cameras (id, name, key) VALUES (1, 'F3', 'f3');
                INSERT INTO keywords (id, name, key) VALUES (1, 'CITY', 'city');
                INSERT INTO features (id, name, key) VALUES (1, 'push +1', 'push +1');
                INSERT INTO lenses (id, name, key) VALUES (1, 'Helios', 'helios');
                INSERT INTO stock (id, film_id, quantity, comment) VALUES (7, 1, 2, 'Old');
                INSERT INTO stock (id, film_id, quantity, failed, failed_comment)
                    VALUES (9, 2, 1, 1, 'Dropped');
                """
            )
            for film, status in ((1, "loaded"), (2, "archived"), (3, "failed")):
                conn.execute(
                    "INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, comment, "
                    "scans_dir, extra, created_at, updated_at) VALUES "
                    "(?, ?, ?, 1, '2025-06-02', 'Shot at EI 400', ?, 'exposure_index = 64', 'c', 'u')",
                    (f"roll-{film}", status, film, f"2025/{film}"),
                )
                for table in ("roll_keywords", "roll_features", "roll_lenses"):
                    conn.execute(
                        f"INSERT INTO {table} VALUES (?, 1)", (f"roll-{film}",)
                    )
            conn.commit()

    def rows(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            tables = ("rolls", "stock", "films", "cameras", "lenses", "roll_lenses",
                      "roll_keywords", "roll_features")  # fmt: skip
            return {
                table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
                for table in tables
            }

    def test_one_value_becomes_equal_bounds_and_nothing_is_guessed(self):
        expected, before = self.rows(), dump(self.path)
        for film in expected["films"]:
            film["iso_min"] = film["iso_max"] = film.pop("iso")
        for roll in expected["rolls"]:
            roll["exposure_index"] = None
        for _ in range(2):  # opened again, nothing changes
            with closing(db.connect(self.old)) as conn:
                self.assertEqual(
                    conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST
                )
                self.assertEqual(
                    films.labels(conn),
                    ["CineStill 800T · 120", "Gold · ISO 200 · 35mm", "Metropolis 100-400"],
                )  # fmt: skip
                self.assertEqual(
                    conn.execute("PRAGMA foreign_key_check").fetchall(), []
                )
                self.assertEqual(
                    films.pick(conn, "Gold", "200-200", "35mm")[1], (200, 200)
                )
                self.assertEqual(
                    stock.add(conn, ("Gold", (200, 200), "35mm"), 1, "Old").id, 7
                )
                stock.take(conn, 7)
            self.assertEqual(self.rows(), expected)
        (copy,) = (self.old / ".roll/backups").iterdir()
        self.assertEqual(dump(copy), before)

    def test_a_failure_leaves_version_5_and_the_copy_opens(self):
        with closing(sqlite3.connect(self.path)) as conn:
            # The last statement of 0006 cannot apply, after the films are changed.
            conn.execute("ALTER TABLE rolls ADD COLUMN exposure_index")
            conn.commit()
        before = dump(self.path)
        with self.assertRaises(sqlite3.OperationalError):
            db.connect(self.old)
        self.assertEqual(dump(self.path), before)
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 5)
        (copy,) = (self.old / ".roll/backups").iterdir()
        self.assertEqual(dump(copy), before)


class TransferTests(ArchiveCase):
    def restore(self, exported):
        target = self.root / "restored"
        archive_db.create_archive(target)
        archive_db.import_archive(target, exported)
        conn = db.connect(target)
        self.addCleanup(conn.close)
        return conn

    def test_an_export_keeps_ranges_unknown_values_and_ei(self):
        ranged = films.pick(self.conn, *FILM.values())
        rolls.create(self.conn, film=ranged, exposure_index=200, **USE)
        rolls.create(self.conn, film=ranged, **USE)
        fixed = films.pick(self.conn, METROPOLIS, 100, "35mm")
        rolls.create(self.conn, film=fixed, exposure_index=800, **USE)
        rolls.create(self.conn, film="Metropolis 100-400", **USE)
        stock.add(self.conn, ranged, 3, "Box")
        stock.add(self.conn, "Unmarked", 1)
        conn = self.restore(archive_db.export_archive(self.archive))
        self.assertEqual(bounds(conn), bounds(self.conn))
        self.assertIn((METROPOLIS, 100, 400, "35mm"), bounds(conn))
        self.assertCountEqual(rolls.list_all(conn), rolls.list_all(self.conn))
        self.assertEqual(
            [(i.film, i.quantity, i.comment) for i in stock.items(conn)],
            [(i.film, i.quantity, i.comment) for i in stock.items(self.conn)],
        )

    def test_a_format_4_export_still_imports(self):
        stock.add(self.conn, films.pick(self.conn, "Gold", 200, "35mm"), 2)
        made = rolls.create(self.conn, film="CineStill 800T", **USE)
        exported = archive_db.export_archive(self.archive)
        manifest = exported / "manifest.toml"
        text = manifest.read_text()
        self.assertIn("format = 5", text)
        manifest.write_text(text.replace("format = 5", "format = 4"))
        conn = self.restore(exported)
        self.assertEqual(
            bounds(conn),
            [("CineStill 800T", None, None, None), ("Gold", 200, 200, "35mm")],
        )
        self.assertEqual(rolls.list_all(conn), [made])

    def test_an_older_exposure_index_is_kept_and_never_read_as_ei(self):
        for old in (
            "exposure_index = 64\n",
            'exposure_index = "box"\nshot = 2025-06-02\n',
            "[exposure_index]\nfirst = 1.5\nat = 2025-07-01T10:00:00+02:00\n",
        ):
            rolls.create(self.conn, film="Gold", extra=old, **USE)
            rolls.create(self.conn, film="Gold", extra=old, exposure_index=800, **USE)
        conn = self.restore(archive_db.export_archive(self.archive))

        def both(conn):
            return [
                (roll.id, roll.exposure_index, tomllib.loads(roll.extra))
                for roll in rolls.list_all(conn)
            ]

        self.assertCountEqual(both(conn), both(self.conn))

    def test_older_exports_and_archives_do_not_know_ei(self):
        made = rolls.create(self.conn, film="Gold", exposure_index=64, **USE)
        exported = archive_db.export_archive(self.archive)
        manifest = exported / "manifest.toml"
        text = manifest.read_text()
        manifest.write_text(text.replace("format = 5", "format = 4"))
        (path,) = (exported / "rolls").iterdir()
        for value in ("64", '"box"'):
            path.write_text(
                path.read_text().replace(
                    "exposure_index = 64", f"exposure_index = {value}"
                )
            )
            source = legacy.read_export(exported, self.archive)
            (record,) = source.rolls
            self.assertEqual((source.errors, len(source.notices)), ([], 1))
            self.assertIsNone(record.fields["exposure_index"])
            self.assertEqual(
                record.fields["extra"].strip(), f"exposure_index = {value}"
            )
        (roll,) = rolls.list_all(self.restore(exported))
        self.assertEqual((roll.id, roll.exposure_index), (made.id, None))

        old = self.root / "toml" / "2025" / "kyoto"
        old.mkdir(parents=True)
        (old / "roll.toml").write_text(
            'status = "loaded"\nfilm = "Gold"\ncamera = "F3"\n'
            "loaded_at = 2025-06-02\nexposure_index = 64\n"
        )
        source = legacy.read_legacy(self.root / "toml")
        (record,) = source.rolls
        self.assertEqual((source.errors, len(source.notices)), ([], 1))
        self.assertNotIn("exposure_index", record.fields)
        self.assertEqual(record.fields["extra"], "exposure_index = 64\n")

    def test_an_export_with_an_invalid_ei_is_refused(self):
        rolls.create(self.conn, film="Gold", exposure_index=200, **USE)
        exported = archive_db.export_archive(self.archive)
        (path,) = (exported / "rolls").iterdir()
        text = path.read_text()
        for value in ("0", '"200"', "true", "1.5"):
            path.write_text(
                text.replace("exposure_index = 200", f"exposure_index = {value}")
            )
            with (
                self.subTest(value),
                self.assertRaisesRegex(ValueError, "exposure_index"),
            ):
                archive_db.import_archive(self.archive, exported)


class RouteChecks:
    """The routes that rl web and rl serve share."""

    def shelf(self):
        return self.client.get("/api/stock").json()

    def check_film_forms(self):
        for iso in INVALID_ISO:
            with self.subTest(iso):
                bad = dict(FILM, film_iso=iso)
                for path, rest in (("stock", dict(quantity=1)), ("rolls", USE)):
                    self.assertEqual(self.post(path, **bad, **rest).status_code, 400)
        self.assertEqual(self.shelf()["films"], [])
        self.assertEqual(rolls.list_all(self.conn), [])
        self.post("stock", **FILM, quantity=2)
        again = self.post("stock", **FILM | dict(film_iso="100 – 400"), quantity=1)
        (film,), (item,) = again.json()["films"], again.json()["stock"]
        self.assertEqual(
            (film["iso"], film["label"]),
            ("100–400", RANGE),
        )
        self.assertEqual(bounds(self.conn), [(METROPOLIS, 100, 400, "35mm")])
        self.assertEqual((item["film"], item["quantity"]), (RANGE, 3))
        return item["id"]

    def check_exposure(self, made, value):
        """Created with value, then changed, cleared and refused on the roll page."""
        self.assertEqual(made.status_code, 200, made.text)
        roll = made.json()
        self.assertEqual(roll["exposure_index"], value)
        path = "rolls/" + roll["id"]
        for sent, kept in (
            (800, 800),
            ("50", 50),
            (None, None),
            (400, 400),
            ("", None),
        ):
            answer = self.post(path, exposure_index=sent)
            self.assertEqual(answer.json()["exposure_index"], kept)
            self.assertEqual(answer.json()["film"], roll["film"])
        self.post(path, exposure_index=200)
        for bad in INVALID_EI:
            with self.subTest(bad):
                answer = self.post(path, exposure_index=bad, comment="Lost")
                self.assertEqual(answer.status_code, 400)
        self.post(path, name="Kyoto")  # a change of something else keeps it
        kept = rolls.get(self.conn, roll["id"])
        self.assertEqual((kept.exposure_index, kept.comment), (200, None))
        return kept

    def test_films_and_rolls(self):
        item = self.check_film_forms()
        for value, rest in ((None, {}), (None, {"exposure_index": ""}), (200, {"exposure_index": "200"})):  # fmt: skip
            made = self.post(f"stock/{item}/load", **USE, **rest)
            self.check_exposure(made, value)
        self.assertEqual(self.shelf()["stock"], [])
        self.check_exposure(self.post("rolls", **FILM, **USE), None)
        made = self.post("rolls", **FILM, **USE, exposure_index=800)
        kept = self.check_exposure(made, 800)
        # The editor of the Fridge.
        edit = dict(previous=RANGE, roll_id=kept.id)
        self.post("films/edit", **edit, exposure_index="640")
        self.assertEqual(rolls.get(self.conn, kept.id).exposure_index, 640)
        self.post("films/edit", **edit, comment="Two speeds")
        self.assertEqual(rolls.get(self.conn, kept.id).exposure_index, 640)
        self.post("films/edit", **edit, exposure_index="")
        self.assertIsNone(rolls.get(self.conn, kept.id).exposure_index)
        self.assertEqual(len(self.shelf()["films"]), 1)


class LocalRouteTests(RouteChecks, test_web.WebCase):
    def test_imported_scans(self):
        ticket = self.preview().json()["ticket"]
        made = self.post("import", ticket=ticket, name="", **USE, **FILM, exposure_index="200")  # fmt: skip
        self.check_exposure(made, 200)
        other = self.base / "other"
        scan(other / "1.jpg")
        roll = rolls.create(self.conn, film="Gold", exposure_index=640, **USE)
        self.post(f"rolls/{roll.id}/scans", path=str(other))
        linked = rolls.get(self.conn, roll.id)
        self.assertEqual((linked.status, linked.exposure_index), ("archived", 640))


class ServerRouteTests(RouteChecks, test_server.ServerCase):
    def test_imported_scans(self):
        self.check_exposure(self.new_roll(**FILM), None)
        self.check_exposure(self.new_roll(**FILM, exposure_index="200"), 200)
        item = stock.add(self.conn, films.pick(self.conn, *FILM.values()), 2)
        taken = self.post(f"stock/{item.id}/import", image=encoded(jpeg()), **USE, exposure_index=800)  # fmt: skip
        self.check_exposure(taken, 800)
        roll = rolls.create(self.conn, film=RANGE, exposure_index=640, **USE)
        seen = {k: getattr(roll, k) for k in ("status", "loaded_at", "film", "camera")}
        answer = self.post(f"rolls/{roll.id}/sheet", image=encoded(jpeg()), seen=seen)
        self.assertEqual(
            (answer.json()["status"], answer.json()["exposure_index"]),
            ("archived", 640),
        )


class CommandTests(CliCase):
    def test_a_range_is_typed_once_and_then_found(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.rl("init", str(archive))
        # A reversed range is asked again.
        answers = [METROPOLIS, "400-100", "1", "100-400", "1"]
        self.assertIn("ISO must", self.rl("stock", "add", answers=answers, input="2\n"))
        self.assertIn(RANGE + " ×2", self.rl("stock", "list"))
        hyphen = RANGE.replace("–", "-")
        self.rl("stock", "add", answers=[hyphen], input="1\n")
        self.assertIn(RANGE + " ×3", self.rl("stock", "list"))
        self.rl("load", answers=[hyphen, "F3", "", ""], input="2025-06-02\n")
        for text in (hyphen, RANGE, METROPOLIS):
            self.assertIn(METROPOLIS, self.rl("search", "--film", text))
        self.assertIn(RANGE, self.rl("stats", "--verbose"))
        (roll,) = rolls.list_all(self.connect(archive))
        self.assertEqual((roll.film, roll.exposure_index), (RANGE, None))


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
