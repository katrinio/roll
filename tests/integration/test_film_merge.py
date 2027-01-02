"""Correcting a film into one that is saved already joins the two, only when confirmed."""

import sqlite3
import threading
import unittest
from contextlib import closing

from roll.app.workspace import db, equipment, films, rolls, stock
from tests.integration.test_web import WebCase

OLD = "Metropolis 100-400"
SAVED = "Metropolis · ISO 100–400 · 35mm"
DETAILS = dict(film="metropolis", film_iso="100-400", film_format="35mm")


class MergeCase(WebCase):
    def setUp(self):
        super().setUp()
        self.saved = films.pick(self.conn, "Metropolis", "100-400", "35mm")
        stock.add(self.conn, self.saved, 5, "Box")
        self.item = stock.add(self.conn, OLD, 2, "Box")
        stock.add(self.conn, OLD, 1, "Fridge door")
        stock.add(self.conn, OLD, 1, "Box", True, "Dropped")
        equipment.ensure_lens(self.conn, "Helios")
        self.roll = rolls.create(
            self.conn,
            film=OLD,
            camera="F3",
            loaded_at="2025-06-02",
            status="archived",
            name="Kyoto",
            comment="Rain",
            exposure_index=200,
            scans_dir="2025/kyoto",
            extra="exposure_index = 64\n",
            keywords=["CITY"],
            features=["push +1"],
            lenses=["Helios"],
        )
        self.other = rolls.create(
            self.conn, film=self.saved, camera="F3", loaded_at="2025-07-02"
        )
        self.one = dict(DETAILS, previous=OLD, stock_id=self.item.id, expected=2)
        self.all = dict(self.one, everywhere=[3, 1])

    def dump(self):
        return [*self.conn.iterdump()]

    def positions(self):
        return sorted(
            (i.film, i.comment, i.quantity, i.failed_comment or "")
            for i in stock.items(self.conn)
        )

    def edit(self, status=200, **data):
        response = self.post("films/edit", **data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()


class MergeTests(MergeCase):
    def test_without_confirmation_nothing_changes(self):
        before = self.dump()
        roll = dict(DETAILS, previous=OLD, roll_id=self.roll.id)
        for data in (
            self.one | dict(quantity=9, comment="New"),
            self.all | dict(quantity=9, comment="New"),
            roll | dict(name="Osaka", comment="Sun", exposure_index=800),
            roll | dict(everywhere=[3, 1]),
            self.one | dict(merge=OLD),  # another film than the one it would join
        ):
            with self.subTest(data):
                answer = self.edit(409, **data)
                self.assertEqual(
                    (answer["reason"], answer["merge"]), ("conflict", SAVED)
                )
                self.assertIn(SAVED, answer["detail"])
                self.assertEqual(self.dump(), before)

    def test_everywhere_keeps_stock_notes_and_rolls(self):
        self.edit(**self.all, merge=SAVED)
        self.assertEqual(
            self.positions(),
            [
                (SAVED, "Box", 1, "Dropped"),
                (SAVED, "Box", 7, ""),
                (SAVED, "Fridge door", 1, ""),
            ],
        )
        joined = rolls.get(self.conn, self.roll.id)
        same = dict(film=SAVED, updated_at=joined.updated_at)
        self.assertEqual(vars(joined), vars(self.roll) | same)
        self.assertEqual(rolls.get(self.conn, self.other.id), self.other)
        self.assertEqual(films.labels(self.conn), [SAVED])
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_one_use_leaves_the_others_and_their_film(self):
        self.edit(**self.one, comment="Fridge", quantity=3, merge=SAVED)
        self.assertEqual(
            self.positions(),
            [
                (OLD, "Box", 1, "Dropped"),
                (OLD, "Fridge door", 1, ""),
                (SAVED, "Box", 5, ""),
                (SAVED, "Fridge", 3, ""),
            ],
        )
        self.assertEqual(rolls.get(self.conn, self.roll.id), self.roll)

    def test_a_failure_on_the_way_leaves_everything(self):
        self.conn.execute(
            "CREATE TRIGGER late BEFORE DELETE ON films "
            "BEGIN SELECT RAISE(ABORT, 'disk'); END"
        )
        before = self.dump()
        self.edit(400, **self.all, quantity=4, merge=SAVED)
        self.assertEqual(self.dump(), before)


class ConcurrentTests(MergeCase):
    def test_what_changed_after_the_question_is_asked_again(self):
        def load():
            stock.take(self.conn, self.item.id)

        def shoot():
            rolls.create(self.conn, film=OLD, camera="F3", loaded_at="2025-08-02")

        def rename():
            self.conn.execute(
                "UPDATE films SET name = 'METROPOLIS' WHERE iso_min = 100"
            )

        def remove():
            rolls.delete(self.conn, self.other.id)
            self.conn.execute("DELETE FROM stock WHERE quantity = 5")
            self.conn.execute("DELETE FROM films WHERE iso_min = 100")

        for change in (load, shoot, rename, remove):
            with self.subTest(change.__name__):
                with closing(sqlite3.connect(":memory:")) as copy:
                    self.conn.backup(copy)
                    change()
                    before = self.dump()
                    self.edit(409, **self.all, merge=SAVED)
                    self.assertEqual(self.dump(), before)
                    copy.backup(self.conn)

    def test_a_film_saved_after_the_page_loaded_is_noticed(self):
        data = dict(self.one, film="Lomo")
        stock.add(self.conn, films.pick(self.conn, "Lomo", "100-400", "35mm"), 1)
        self.assertEqual(self.edit(409, **data)["merge"], "Lomo · ISO 100–400 · 35mm")

    def test_merges_and_loads_at_once_lose_nothing(self):
        (target,) = [i for i in stock.items(self.conn) if i.quantity == 5]
        start = threading.Barrier(4)
        results = []

        def merge(conn):
            rolls.correct_film(
                conn, OLD, tuple(DETAILS.values()), stock_id=self.item.id,
                roll_id=None, expected=2, everywhere=(3, 1), changes={}, merge=SAVED,
            )  # fmt: skip

        def work(action):
            with closing(db.connect(self.root)) as conn:
                start.wait()
                try:
                    action(conn)
                    results.append("saved")
                except rolls.StatusChanged:
                    results.append("conflict")

        actions = (
            merge,
            merge,
            lambda conn: stock.restock(conn, target.id, 10),
            lambda conn: stock.take(conn, target.id, 2),
        )
        threads = [threading.Thread(target=work, args=(a,)) for a in actions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), ["conflict", "saved", "saved", "saved"])
        self.assertEqual(
            self.positions(),
            [
                (SAVED, "Box", 1, "Dropped"),
                (SAVED, "Box", 15, ""),
                (SAVED, "Fridge door", 1, ""),
            ],
        )


if __name__ == "__main__":
    unittest.main()
