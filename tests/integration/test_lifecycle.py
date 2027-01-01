"""The film lifecycle in the database, over the API, in the CLI, and what upgrades to it."""

import itertools
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from roll.app.archive.sheet_watch import sync_sheets
from roll.app.workspace import archive_db, db, rolls, server_catalog, stock
from tests.support import ArchiveCase, scan
from tests.integration.test_cli_flows import CliCase
from tests.integration.test_server import ServerCase, encoded, jpeg
from tests.integration.test_web import WebCase

STAGES = ("loaded", "processing", "archived")
MOVES = {
    "loaded": {"processing", "failed"},
    "processing": {"loaded", "archived", "failed"},
    "archived": {"processing", "failed"},
}


def make_roll(conn, **values):
    defaults = dict(film="Gold", camera="F3", loaded_at="2025-06-02")
    return rolls.create(conn, **(defaults | values))


def positions(conn):
    return [
        (i.film, i.quantity, i.comment, i.failed, i.failed_comment)
        for i in stock.items(conn)
    ]


class TransitionTests(ArchiveCase):
    def test_only_the_next_stage_one_step_back_and_failed(self):
        stock.add(self.conn, "Gold", 1)
        for old, new in itertools.product(MOVES, (*STAGES, "failed", "processed")):
            with self.subTest(f"{old} -> {new}"):
                roll = make_roll(self.conn, status=old, comment="Box 3")
                if new in MOVES[old]:
                    changed = rolls.set_status(self.conn, roll.id, new)
                    self.assertEqual((changed.status, changed.comment), (new, "Box 3"))
                else:
                    with self.assertRaises(ValueError):
                        rolls.set_status(self.conn, roll.id, new)
                    self.assertEqual(rolls.get(self.conn, roll.id), roll)
        self.assertEqual(positions(self.conn), [("Gold", 1, None, False, None)])

    def test_a_failed_roll_goes_back_only_to_where_it_was(self):
        for stage in STAGES:
            with self.subTest(stage):
                roll = make_roll(self.conn, status=stage, comment="Box 3")
                rolls.set_status(
                    self.conn, roll.id, "failed", failed_comment=" Light leak "
                )
                conn = self.connect()  # nothing lives in memory only
                failed = rolls.get(conn, roll.id)
                self.assertEqual(
                    (failed.failed_from, failed.failed_comment, failed.comment),
                    (stage, "Light leak", "Box 3"),
                )
                for other in {*STAGES, "failed"} - {stage}:
                    with self.assertRaises(ValueError):
                        rolls.set_status(conn, roll.id, other)
                back = rolls.set_status(conn, roll.id, stage)
                self.assertEqual(
                    (back.status, back.failed_from, back.failed_comment, back.comment),
                    (stage, None, None, "Box 3"),
                )

    def test_a_roll_that_failed_before_the_upgrade_goes_to_a_chosen_stage(self):
        for stage in STAGES:
            with self.subTest(stage):
                roll = make_roll(self.conn, status="failed")
                self.assertIsNone(roll.failed_from)
                back = rolls.set_status(self.conn, roll.id, stage)
                self.assertEqual((back.status, back.failed_from), (stage, None))

    def test_a_status_changed_meanwhile_is_refused(self):
        roll = make_roll(self.conn)
        rolls.set_status(self.connect(), roll.id, "processing")
        # Allowed from processing too, but the user saw loaded.
        with self.assertRaises(rolls.StatusChanged):
            rolls.set_status(
                self.conn, roll.id, "failed", expected="loaded", failed_comment="x"
            )
        self.assertEqual(rolls.get(self.conn, roll.id).status, "processing")

    def test_a_sheet_added_on_purpose_finishes_the_roll(self):
        passed = [("loaded", "processing"), ("processing", "archived")]
        for status, end, steps in (
            ("loaded", "archived", passed),
            ("processing", "archived", passed[1:]),
            ("archived", "archived", []),
            ("failed", "failed", []),
        ):
            with self.subTest(status):
                roll = make_roll(self.conn, status=status)
                done, taken = rolls.finish(self.conn, roll.id)
                self.assertEqual((done.status, taken), (end, steps))


class FailedStockTests(ArchiveCase):
    def test_failed_films_keep_their_note_and_reason_apart(self):
        plain = stock.add(self.conn, "Gold", 4, "Expired 2022")
        for reason in ("Dropped", None, " Dropped ", "X-ray"):
            stock.fail(self.conn, plain.id, reason)
        self.assertEqual(
            sorted(positions(self.conn), key=str),
            [
                ("Gold", 1, "Expired 2022", True, "X-ray"),
                ("Gold", 1, "Expired 2022", True, None),
                ("Gold", 2, "Expired 2022", True, "Dropped"),
            ],
        )
        self.assertEqual(stock.available(self.conn), [])
        for item in stock.items(self.conn):
            with self.assertRaises(stock.StockGone):
                rolls.load_from_stock(
                    self.conn, item.id, camera="F3", loaded_at="2025-06-02"
                )
            for _ in range(item.quantity):
                stock.restore(self.conn, item.id)
        self.assertEqual(
            positions(self.conn), [("Gold", 4, "Expired 2022", False, None)]
        )

    def test_a_film_already_used_or_restored_is_refused(self):
        item = stock.add(self.conn, "Gold", 1)
        with self.assertRaises(stock.StockGone):
            stock.restore(self.conn, item.id)
        failed = stock.fail(self.conn, item.id)
        with self.assertRaises(stock.StockGone):
            stock.fail(self.conn, item.id)
        stock.restore(self.conn, failed.id)
        with self.assertRaises(stock.StockGone):
            stock.restore(self.conn, failed.id)
        self.assertEqual(positions(self.conn), [("Gold", 1, None, False, None)])


def version_4_archive(archive: Path) -> dict[str, str]:
    """An archive as 0.23 left it. Returns the ids of its rolls and the status each gets."""
    (archive / ".roll/sheets").mkdir(parents=True)
    cases = {
        # name: old status, has a folder, sheet in the folder, uploaded sheet, new status
        "sheet": ("processed", True, True, False, "archived"),
        "uploaded": ("processed", False, False, True, "archived"),
        "scans": ("processed", True, False, False, "processing"),
        "waiting": ("processed", False, False, False, "processing"),
        "loaded": ("loaded", False, False, False, "loaded"),
        "returned": ("loaded", True, True, False, "loaded"),
        "failed": ("failed", True, True, False, "failed"),
    }
    expected = {}
    with closing(sqlite3.connect(db.db_path(archive))) as conn:
        for number, sql in db.migrations()[:4]:
            conn.executescript(sql + f"\nPRAGMA user_version = {number};")
        conn.executescript(
            """
            INSERT INTO films (id, name, key) VALUES (1, 'Gold', 'gold');
            INSERT INTO cameras (id, name, key) VALUES (1, 'F3', 'f3');
            INSERT INTO keywords (id, name, key) VALUES (1, 'CITY', 'city');
            INSERT INTO features (id, name, key) VALUES (1, 'push +1', 'push +1');
            INSERT INTO lenses (id, name, key) VALUES (1, 'Helios', 'helios');
            INSERT INTO stock (id, film_id, quantity, comment) VALUES (7, 1, 2, 'Old');
            """
        )
        for number, (name, case) in enumerate(cases.items()):
            status, folder, sheet, uploaded, expected_status = case
            roll_id = f"00000000-0000-4000-8000-{number:012}"
            scans_dir = f"2025/{name}" if folder else None
            conn.execute(
                "INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, name, "
                "comment, scans_dir, created_at, updated_at) "
                "VALUES (?, ?, 1, 1, '2025-06-02', ?, 'Box', ?, 'made', 'changed')",
                (roll_id, status, name, scans_dir),
            )
            for table in ("roll_keywords", "roll_features", "roll_lenses"):
                conn.execute(f"INSERT INTO {table} VALUES (?, 1)", (roll_id,))
            if folder:
                scan(archive / scans_dir / "01.jpg")
            if sheet:
                scan(archive / scans_dir / "contact-sheet.jpg", "blue")
            if uploaded:
                scan(archive / f".roll/sheets/{roll_id}.jpg", "blue")
            expected[roll_id] = expected_status
        conn.commit()
    return expected


def pictures(archive):
    return {p: p.read_bytes() for p in archive.rglob("*.jpg")}


def version(archive):
    with closing(sqlite3.connect(db.db_path(archive))) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name).resolve() / "archive"
        self.expected = version_4_archive(self.archive)

    def statuses(self, archive=None):
        with closing(db.connect(archive or self.archive)) as conn:
            return {roll.id: roll.status for roll in rolls.list_all(conn)}

    def test_processed_splits_by_the_sheet_and_nothing_else_changes(self):
        before = pictures(self.archive)
        with closing(sqlite3.connect(db.db_path(self.archive))) as conn:
            conn.row_factory = sqlite3.Row
            old = {row["id"]: dict(row) for row in conn.execute("SELECT * FROM rolls")}
        self.assertEqual(self.statuses(), self.expected)
        with closing(db.connect(self.archive)) as conn:
            for roll in rolls.list_all(conn):
                self.assertEqual(
                    (roll.keywords, roll.features, roll.lenses),
                    (["CITY"], ["push +1"], ["Helios"]),
                )
                self.assertEqual((roll.failed_from, roll.failed_comment), (None, None))
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT * FROM rolls"):
                same = {k: row[k] for k in old[row["id"]] if k != "status"}
                was = {k: v for k, v in old[row["id"]].items() if k != "status"}
                self.assertEqual(same, was)
            conn.row_factory = None
            self.assertEqual([i.id for i in stock.items(conn)], [7])
            self.assertEqual(positions(conn), [("Gold", 2, "Old", False, None)])
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(pictures(self.archive), before)
        (copy,) = (self.archive / ".roll/backups").iterdir()
        with closing(sqlite3.connect(copy)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)
            kept = dict(conn.execute("SELECT id, status FROM rolls"))
        self.assertEqual(kept, {key: row["status"] for key, row in old.items()})

    def test_a_failure_midway_leaves_version_4_and_the_next_start_finishes(self):
        with (
            patch(
                "roll.app.workspace.statuses.contact_sheet",
                side_effect=[True, OSError("disk")],
            ),
            self.assertRaises(OSError),
        ):
            db.connect(self.archive)
        self.assertEqual(version(self.archive), 4)
        with closing(sqlite3.connect(db.db_path(self.archive))) as conn:
            count = "SELECT count(*) FROM rolls WHERE status = 'processed'"
            self.assertEqual(conn.execute(count).fetchone()[0], 4)
            before = [*conn.iterdump()]
        (copy,) = (self.archive / ".roll/backups").iterdir()
        with closing(sqlite3.connect(copy)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual([*conn.iterdump()], before)
        self.assertEqual(self.statuses(), self.expected)

    def test_parallel_and_repeated_starts_upgrade_once(self):
        start, errors = threading.Barrier(4), []

        def open_archive():
            start.wait()
            try:
                self.statuses()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=open_archive) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.statuses(), self.expected)
        with closing(db.connect(self.archive)) as conn:
            (waiting,) = [r for r in rolls.list_all(conn) if r.name == "waiting"]
            rolls.set_status(conn, waiting.id, "archived")
            rolls.set_status(conn, waiting.id, "processing")
        self.assertEqual(self.statuses(), self.expected)

    def test_each_database_is_upgraded_on_its_own(self):
        other = self.archive.with_name("other")
        version_4_archive(other)
        with closing(sqlite3.connect(db.db_path(other))) as conn:
            conn.execute("ALTER TABLE stock ADD COLUMN failed")  # 0005 cannot apply
        with self.assertRaises(sqlite3.OperationalError):
            db.connect(other)
        self.assertEqual(self.statuses(), self.expected)
        self.assertEqual((version(self.archive), version(other)), (db.LATEST, 4))


class TransferTests(ArchiveCase):
    def restore(self, exported, prepare=lambda target: None):
        target = self.root / "restored"
        archive_db.create_archive(target)
        prepare(target)
        archive_db.import_archive(target, exported)
        conn = db.connect(target)
        self.addCleanup(conn.close)
        return conn

    def test_an_export_keeps_what_is_known_of_failed_films(self):
        for stage in STAGES:
            roll = make_roll(self.conn, status=stage)
            rolls.set_status(self.conn, roll.id, "failed", failed_comment="Torn")
            make_roll(self.conn, status=stage)
        make_roll(self.conn, status="failed")
        item = stock.add(self.conn, "Gold", 3, "Old")
        stock.fail(self.conn, item.id, "Dropped")
        stock.fail(self.conn, item.id)
        conn = self.restore(archive_db.export_archive(self.archive))
        self.assertCountEqual(rolls.list_all(conn), rolls.list_all(self.conn))
        self.assertEqual(positions(conn), positions(self.conn))

    def test_a_format_3_export_splits_processed_by_the_sheets_in_place(self):
        made = {
            name: make_roll(self.conn, status=status, name=name, scans_dir=folder)
            for name, status, folder in (
                ("sheet", "archived", "2025/sheet"),
                ("scans", "archived", "2025/scans"),
                ("uploaded", "archived", None),
                ("failed", "failed", None),
                ("loaded", "loaded", None),
            )
        }
        exported = archive_db.export_archive(self.archive)
        for path in [exported / "manifest.toml", *(exported / "rolls").iterdir()]:
            text = path.read_text().replace("format = 4", "format = 3")
            path.write_text(text.replace('"archived"', '"processed"'))

        def copy_scans(target):
            scan(target / "2025/scans/01.jpg")
            scan(target / "2025/sheet/contact-sheet.jpg")
            scan(target / f".roll/sheets/{made['uploaded'].id}.jpg")

        conn = self.restore(exported, copy_scans)
        self.assertEqual(
            {roll.name: roll.status for roll in rolls.list_all(conn)},
            {
                "sheet": "archived",
                "scans": "processing",
                "uploaded": "archived",
                "failed": "failed",
                "loaded": "loaded",
            },
        )

    def test_an_export_with_an_impossible_failure_is_refused(self):
        make_roll(self.conn)
        for line in ('failed_from = "loaded"', 'failed_comment = "x"'):
            with self.subTest(line):
                exported = archive_db.export_archive(
                    self.archive, self.root / line.split()[0]
                )
                (path,) = (exported / "rolls").iterdir()
                path.write_text(line + "\n" + path.read_text())
                with self.assertRaises(ValueError):
                    self.restore(exported)


class ApiTests(WebCase):
    def move(self, roll, status, expected, **data):
        return self.post(
            f"rolls/{roll}/status", status=status, expected=expected, **data
        )

    def test_the_server_says_where_a_roll_can_go(self):
        roll = make_roll(self.conn).id
        self.assertEqual(self.listed()[0]["next"], ["processing", "failed"])
        moved = self.move(roll, "processing", "loaded").json()
        self.assertEqual(moved["next"], ["loaded", "archived", "failed"])
        failed = self.move(
            roll, "failed", "processing", failed_comment="Light leak"
        ).json()
        self.assertEqual(
            (failed["failed_from"], failed["failed_comment"], failed["next"]),
            ("processing", "Light leak", ["processing"]),
        )
        back = self.move(roll, "processing", "failed").json()
        self.assertEqual((back["failed_from"], back["failed_comment"]), (None, ""))
        old = make_roll(self.conn, status="failed").id
        (shown,) = [r for r in self.listed() if r["id"] == old]
        self.assertEqual(shown["next"], list(STAGES))

    def test_refusals_change_nothing(self):
        roll = make_roll(self.conn).id
        for status, expected, code in (
            ("archived", "loaded", 400),
            ("processed", "loaded", 400),
            ("failed", "processing", 409),
        ):
            with self.subTest(status):
                self.assertEqual(self.move(roll, status, expected).status_code, code)
        self.move(roll, "processing", "loaded")
        repeated = self.move(roll, "processing", "loaded")
        self.assertEqual(
            (repeated.status_code, repeated.json()["reason"]), (409, "conflict")
        )
        self.assertEqual(rolls.get(self.conn, roll).status, "processing")

    def test_one_film_of_the_stock_fails_and_comes_back(self):
        item = stock.add(self.conn, "Gold", 2, "Old")
        shelf = self.post(f"stock/{item.id}/fail", failed_comment="Dropped").json()
        left, failed = shelf["stock"]
        self.assertEqual(
            (left["status"], left["quantity"], left["next"]),
            ("available", 1, ["loaded", "failed"]),
        )
        self.assertEqual(
            (failed["status"], failed["failed_comment"], failed["next"]),
            ("failed", "Dropped", ["available"]),
        )
        self.post(f"stock/{failed['id']}/restore")
        self.assertEqual(positions(self.conn), [("Gold", 2, "Old", False, None)])
        self.assertEqual(self.post(f"stock/{failed['id']}/restore").status_code, 409)

    def test_only_a_complete_sheet_archives_the_roll(self):
        roll = make_roll(self.conn).id
        (self.source / "2.jpg").write_bytes(b"truncated")
        answer = self.post(f"rolls/{roll}/scans", path=str(self.source))
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(
            (answer.json()["status"], answer.json()["scans"]), ("loaded", True)
        )
        self.assertIn("scans are saved", answer.json()["notice"])
        folder = self.root / rolls.get(self.conn, roll).scans_dir
        self.assertEqual((folder / "2.jpg").read_bytes(), b"truncated")

        scan(folder / "2.jpg")
        built = self.post(f"rolls/{roll}/sheet").json()
        self.assertEqual((built["status"], built["sheet"]), ("archived", True))
        self.assertNotIn("notice", built)

    def test_scans_added_to_a_failed_roll_leave_it_failed(self):
        roll = make_roll(self.conn).id
        self.move(roll, "failed", "loaded", failed_comment="Torn")
        added = self.post(f"rolls/{roll}/scans", path=str(self.source)).json()
        self.assertEqual(
            (added["status"], added["failed_comment"], added["scans"]),
            ("failed", "Torn", True),
        )

    def test_an_automatic_sheet_changes_no_status(self):
        roll = make_roll(self.conn, status="processing", scans_dir="2025/06-02").id
        scan(self.root / "2025/06-02/01.jpg")
        list(sync_sheets([self.root], warn=self.fail))
        (shown,) = self.listed()
        self.assertEqual((shown["status"], shown["sheet"]), ("processing", True))
        self.move(roll, "archived", "processing")
        (self.root / "2025/06-02/contact-sheet.jpg").unlink()
        self.assertEqual(self.listed()[0]["status"], "archived")


class UploadTests(ServerCase):
    def test_a_sheet_that_is_not_saved_changes_no_status(self):
        roll = make_roll(self.conn).id
        with patch.object(
            server_catalog, "NamedTemporaryFile", side_effect=OSError("disk full")
        ):
            self.assertEqual(self.attach(roll, jpeg()).status_code, 400)
        self.assertEqual(
            self.post(f"rolls/{roll}/sheet", image=encoded(b"no")).status_code, 400
        )
        self.assertEqual(rolls.get(self.conn, roll).status, "loaded")
        self.assertEqual(self.attach(roll, jpeg()).json()["status"], "archived")

    def test_a_failed_roll_takes_a_sheet_and_stays_failed(self):
        roll = make_roll(self.conn, status="failed").id
        shown = self.attach(roll, jpeg()).json()
        self.assertEqual((shown["status"], shown["sheet"]), ("failed", True))


class CommandTests(CliCase):
    def setUp(self):
        super().setUp()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.rl("init", str(self.archive))
        self.conn = self.connect(self.archive)

    def test_stages_failure_and_restore(self):
        roll = make_roll(self.conn).id

        def status():
            found = rolls.get(self.conn, roll)
            return found.status, found.failed_from, found.failed_comment

        self.rl("stock", "process", answers=["1"])
        self.assertEqual(status(), ("processing", None, None))
        self.rl("stock", "process", code=1)
        self.rl("stock", "archive", answers=["1"])
        self.assertEqual(status(), ("archived", None, None))
        self.rl("stock", "failed", answers=["1", "Torn"])
        self.assertEqual(status(), ("failed", "archived", "Torn"))
        self.rl("stock", "restore", answers=["1"])
        self.assertEqual(status(), ("archived", None, None))
        self.rl(
            "batch",
            "--status",
            "archived",
            "--set-status",
            "processing",
            input="y\n",
        )
        self.assertEqual(status(), ("processing", None, None))

    def test_a_film_of_the_stock_fails_and_comes_back(self):
        stock.add(self.conn, "Gold", 2, "Old")
        self.rl("stock", "failed", answers=["1", ""])
        self.assertEqual(
            positions(self.conn),
            [("Gold", 1, "Old", False, None), ("Gold", 1, "Old", True, None)],
        )
        self.assertIn("failed", self.rl("stock", "list"))
        self.assertIn("available 1", self.rl("status"))
        self.rl("stock", "restore", answers=["1"])
        self.assertEqual(positions(self.conn), [("Gold", 2, "Old", False, None)])

    def test_a_roll_that_failed_before_the_upgrade_asks_for_its_stage(self):
        roll = make_roll(self.conn, status="failed").id
        self.rl("stock", "restore", answers=["1", "2"])
        self.assertEqual(rolls.get(self.conn, roll).status, "processing")

    def test_the_old_status_is_refused_and_not_silently_empty(self):
        make_roll(self.conn)
        for args in (
            ("search", "--status", "processed"),
            ("batch", "--status", "processed", "--set-status", "loaded"),
            ("batch", "--set-status", "processed"),
        ):
            with self.subTest(args):
                self.assertIn("processing", self.rl(*args, code=2))

    def test_scans_without_a_complete_sheet_keep_the_status(self):
        roll = make_roll(self.conn).id
        card = self.root / "card"
        card.mkdir()
        (card / "01.jpg").write_bytes(b"truncated")
        self.rl("scans", str(card), answers=["1"])
        found = rolls.get(self.conn, roll)
        self.assertEqual(found.status, "loaded")
        self.assertTrue((self.archive / found.scans_dir / "01.jpg").is_file())


if __name__ == "__main__":
    unittest.main()
