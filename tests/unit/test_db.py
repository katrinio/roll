import sqlite3
import tempfile
import unittest
from pathlib import Path

from roll.app.workspace import db, dictionaries, rolls, stock
from tests.support import ArchiveCase


class DatabaseTests(unittest.TestCase):
    def test_connect_never_creates_a_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            (archive / ".roll").mkdir()
            with self.assertRaises(FileNotFoundError):
                db.connect(archive)
            self.assertFalse(db.db_path(archive).exists())

    def test_unsupported_version_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            (archive / ".roll").mkdir()
            conn = db.create(db.db_path(archive))
            conn.execute(f"PRAGMA user_version = {db.LATEST + 1}")
            conn.close()
            with self.assertRaises(ValueError):
                db.connect(archive)


class SchemaTests(ArchiveCase):
    def test_invalid_dates_fail_the_check_constraint(self):
        self.conn.execute("INSERT INTO films (name, key) VALUES ('F', 'f')")
        self.conn.execute("INSERT INTO cameras (name, key) VALUES ('C', 'c')")
        for value in ["2025-13-01", "2025-02-30", "soon"]:
            with self.subTest(value), self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(
                    "INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, "
                    "created_at, updated_at) VALUES (?, 'loaded', 1, 1, ?, '', '')",
                    (value, value),
                )


class DictionaryTests(ArchiveCase):
    def test_values_match_by_folded_key(self):
        first = dictionaries.ensure(self.conn, "films", " Ильфорд  HP5 ")
        self.assertEqual(dictionaries.ensure(self.conn, "films", "ильфорд hp5"), first)
        dictionaries.ensure(self.conn, "keywords", "пицца")
        self.assertEqual(dictionaries.values(self.conn, "films"), ["Ильфорд  HP5"])
        self.assertEqual(dictionaries.values(self.conn, "keywords"), ["ПИЦЦА"])

    def test_rename_keeps_links_and_refuses_existing_values(self):
        roll = make_roll(self.conn, film="Gold")
        dictionaries.ensure(self.conn, "films", "Portra")
        dictionaries.rename(self.conn, "films", "gold", "Kodak Gold")
        self.assertEqual(rolls.get(self.conn, roll.id).film, "Kodak Gold")
        with self.assertRaises(ValueError):
            dictionaries.rename(self.conn, "films", "Kodak Gold", "PORTRA")

    def test_merge_moves_links_without_duplicates(self):
        both = make_roll(self.conn, keywords=["city", "night"])
        one = make_roll(self.conn, keywords=["city"])
        dictionaries.merge(self.conn, "keywords", "city", "night")
        self.assertEqual(rolls.get(self.conn, both.id).keywords, ["NIGHT"])
        self.assertEqual(rolls.get(self.conn, one.id).keywords, ["NIGHT"])
        self.assertEqual(dictionaries.values(self.conn, "keywords"), ["NIGHT"])

        stock.add(self.conn, "Gold", 2)
        roll = make_roll(self.conn, film="Gold")
        make_roll(self.conn, film="Portra")
        dictionaries.merge(self.conn, "films", "Gold", "Portra")
        self.assertEqual(rolls.get(self.conn, roll.id).film, "Portra")
        self.assertEqual([i.film for i in stock.items(self.conn)], ["Portra"])
        self.assertNotIn("Gold", dictionaries.values(self.conn, "films"))


class StockTests(ArchiveCase):
    def test_positions_merge_only_with_the_same_comment(self):
        stock.add(self.conn, "Kodak Gold 200", 3)
        stock.add(self.conn, "kodak gold 200", 1)
        stock.add(self.conn, "Kodak Gold 200", 1, "Expired in 2022")
        self.assertEqual(
            [(i.film, i.quantity, i.comment) for i in stock.items(self.conn)],
            [("Kodak Gold 200", 4, None), ("Kodak Gold 200", 1, "Expired in 2022")],
        )

    def test_take_decrements_and_deletes_empty_positions(self):
        item = stock.add(self.conn, "HP5", 2)
        stock.take(self.conn, item.id)
        self.assertEqual(stock.get(self.conn, item.id).quantity, 1)
        with self.assertRaises(ValueError):
            stock.take(self.conn, item.id, 2)
        stock.take(self.conn, item.id)
        self.assertEqual(stock.items(self.conn), [])
        for quantity in [0, -1, True, "1"]:
            with self.subTest(quantity), self.assertRaises(ValueError):
                stock.add(self.conn, "HP5", quantity)


class RollTests(ArchiveCase):
    def test_create_normalizes_terms_and_defaults(self):
        roll = make_roll(
            self.conn, keywords=["night", "City", "CITY"], features=["push +1"]
        )
        self.assertEqual(roll.keywords, ["CITY", "NIGHT"])
        self.assertEqual(roll.features, ["push +1"])
        self.assertEqual(
            (roll.status, roll.name, roll.scans_dir), ("loaded", None, None)
        )
        self.assertEqual(roll.original_source, "unknown")
        self.assertEqual(len(roll.id), 36)

    def test_update_validates_fields(self):
        roll = make_roll(self.conn)
        updated = rolls.update(
            self.conn, roll.id, camera="Leica M6", name=" Trip ", comment=""
        )
        self.assertEqual(
            (updated.camera, updated.name, updated.comment), ("Leica M6", "Trip", None)
        )
        for value in ["2025-6-2", "20250602", "2025-02-30", ""]:
            with self.subTest(value), self.assertRaises(ValueError):
                rolls.update(self.conn, roll.id, loaded_at=value)
        with self.assertRaises(TypeError):
            rolls.update(self.conn, roll.id, status="processing")

    def test_update_saves_the_original_and_its_copy(self):
        roll = make_roll(self.conn)
        saved = dict(
            original_source="slide", digital_copy="photo", original_status="lost"
        )
        rolls.update(self.conn, roll.id, **saved)
        stored = rolls.get(self.connect(), roll.id)
        self.assertEqual({name: getattr(stored, name) for name in saved}, saved)
        cleared = rolls.update(self.conn, roll.id, digital_copy=" ")
        self.assertEqual(
            (cleared.original_source, cleared.digital_copy, cleared.original_status),
            ("slide", "unknown", "lost"),
        )

    def test_a_refused_update_changes_nothing(self):
        roll = make_roll(self.conn)
        before = list(self.conn.iterdump())
        with self.assertRaises(ValueError):
            rolls.update(
                self.conn,
                roll.id,
                name="Trip",
                camera="New camera",  # stored in its dictionary before the date fails
                loaded_at="2025-02-30",
            )
        self.assertEqual(list(self.conn.iterdump()), before)

    def test_terms_can_be_added_and_removed(self):
        roll = make_roll(self.conn, keywords=["city"])
        roll = rolls.add_terms(self.conn, roll.id, "keywords", ["night", "CITY"])
        self.assertEqual(roll.keywords, ["CITY", "NIGHT"])
        roll = rolls.remove_terms(self.conn, roll.id, "keywords", ["city", "absent"])
        self.assertEqual(roll.keywords, ["NIGHT"])

    def test_load_from_stock_is_atomic(self):
        item = stock.add(self.conn, "Gold", 2, "Expired")
        roll = rolls.load_from_stock(
            self.conn, item.id, camera="F3", loaded_at="2025-06-02"
        )
        self.assertEqual((roll.film, roll.comment), ("Gold", "Expired"))
        self.assertEqual(stock.get(self.conn, item.id).quantity, 1)

        with self.assertRaises(ValueError):
            rolls.load_from_stock(self.conn, item.id, camera="F3", loaded_at="later")
        self.assertEqual(stock.get(self.conn, item.id).quantity, 1)
        self.assertEqual(len(rolls.list_all(self.conn)), 1)

        roll = rolls.load_from_stock(
            self.conn, item.id, camera="F3", loaded_at="2025-06-03", comment=""
        )
        self.assertIsNone(roll.comment)
        self.assertEqual(stock.items(self.conn), [])

    def test_stock_edits_refuse_stale_views(self):
        gold = stock.add(self.conn, "Gold", 2)
        expired = stock.add(self.conn, "Gold", 1, "Expired")
        stock.take(self.conn, gold.id)  # another session loads one meanwhile

        with self.assertRaises(stock.StockChanged):
            stock.set_quantity(self.conn, gold.id, 5, expected=2)
        self.assertEqual(stock.restock(self.conn, gold.id, 2).quantity, 3)
        self.assertEqual(
            stock.set_quantity(self.conn, gold.id, 4, expected=3).quantity, 4
        )
        with self.assertRaises(ValueError):
            stock.set_comment(self.conn, gold.id, " Expired ")
        self.assertEqual(stock.set_comment(self.conn, gold.id, "Box").comment, "Box")
        stock.take(self.conn, expired.id)
        for action in (
            lambda: stock.restock(self.conn, expired.id, 1),
            lambda: stock.set_comment(self.conn, expired.id, ""),
        ):
            with self.assertRaises(stock.StockGone):
                action()

    def test_extra_keeps_toml_and_refuses_known_fields(self):
        extra = 'shot_on = 2025-06-02\nscore = 4.5\n[lab]\nname = "X"\n'
        self.assertEqual(make_roll(self.conn, extra=extra).extra, extra)
        for bad in ['film = "Gold"\n', "not toml"]:
            with self.subTest(bad), self.assertRaises(ValueError):
                make_roll(self.conn, extra=bad)

    def test_list_is_newest_first(self):
        old = make_roll(self.conn, loaded_at="2024-01-01")
        new = make_roll(self.conn, loaded_at="2025-01-01")
        self.assertEqual([r.id for r in rolls.list_all(self.conn)], [new.id, old.id])


def make_roll(conn, **values):
    defaults = dict(film="Gold", camera="F3", loaded_at="2025-06-02")
    return rolls.create(conn, **{**defaults, **values})


if __name__ == "__main__":
    unittest.main()
