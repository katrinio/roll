import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from roll.app.archive.selection import select_rolls
from roll.web.web_rolls import sheet_path
from roll.app.workspace import archive_db, db, dictionaries, films, rolls, stock
from roll.web.server import create_app
from tests.support import ArchiveCase, scan

V1_ROLL = "6f1c1f4e-2d4b-4f5e-9a51-2b3c4d5e6f70"


def version_1_archive(root: Path) -> Path:
    """An archive as the previous release left it: schema 1 with links and a sheet."""
    archive = root / "archive"
    (archive / ".roll").mkdir(parents=True)
    conn = sqlite3.connect(db.db_path(archive))
    conn.executescript(db.migrations()[0][1] + "\nPRAGMA user_version = 1;")
    conn.executescript(
        """
        INSERT INTO films (id, name, key) VALUES (1, 'Kodak Portra 400', 'kodak portra 400'),
                                                 (2, 'Unused Film', 'unused film');
        INSERT INTO cameras (id, name, key) VALUES (1, 'Pentax KM', 'pentax km');
        INSERT INTO keywords (id, name, key) VALUES (1, 'CITY', 'city');
        INSERT INTO features (id, name, key) VALUES (1, 'push +1', 'push +1');
        INSERT INTO stock (id, film_id, quantity, comment) VALUES (7, 1, 2, 'Expired');
        """
    )
    conn.execute(
        "INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, scans_dir, "
        "created_at, updated_at) VALUES (?, 'processed', 1, 1, '2025-06-02', "
        "'2025/06-02', 't', 't')",
        (V1_ROLL,),
    )
    conn.execute("INSERT INTO roll_keywords VALUES (?, 1)", (V1_ROLL,))
    conn.execute("INSERT INTO roll_features VALUES (?, 1)", (V1_ROLL,))
    conn.commit()
    conn.close()
    scan(archive / "2025/06-02/01.jpg")
    scan(archive / "2025/06-02/contact-sheet.jpg", "blue")
    return archive


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = version_1_archive(Path(tmp.name))
        self.backups = self.archive / ".roll" / "backups"

    def connect(self):
        conn = db.connect(self.archive)
        self.addCleanup(conn.close)
        return conn

    def test_upgrade_keeps_every_link_and_guesses_nothing(self):
        sheet = (self.archive / "2025/06-02/contact-sheet.jpg").read_bytes()
        conn = self.connect()
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST)
        roll = rolls.get(conn, V1_ROLL)
        self.assertEqual(
            (roll.film, roll.camera, roll.keywords, roll.features, roll.scans_dir),
            ("Kodak Portra 400", "Pentax KM", ["CITY"], ["push +1"], "2025/06-02"),
        )
        self.assertEqual(
            [(i.id, i.film, i.quantity, i.comment) for i in stock.items(conn)],
            [(7, "Kodak Portra 400", 2, "Expired")],
        )
        self.assertEqual(
            [(f["id"], f["name"], f["iso"], f["format"]) for f in films.items(conn)],
            [(1, "Kodak Portra 400", None, None), (2, "Unused Film", None, None)],
        )
        self.assertEqual(
            rolls.create(
                conn, film="kodak portra 400", camera="F3", loaded_at="2025-07-01"
            ).film,
            "Kodak Portra 400",
        )
        self.assertEqual(len(films.items(conn)), 2)  # found by its old name
        self.assertEqual(sheet_path(self.archive, roll).read_bytes(), sheet)

        (copy,) = self.backups.iterdir()
        self.assertRegex(copy.name, r"^roll-.*-v1\.db$")
        with sqlite3.connect(copy) as old:
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(old.execute("SELECT count(*) FROM rolls").fetchone()[0], 1)

    def test_running_again_or_in_parallel_changes_nothing(self):
        start, errors = threading.Barrier(4), []

        def open_archive():
            start.wait()
            try:
                db.connect(self.archive).close()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=open_archive) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        copies = list(self.backups.iterdir())
        conn = self.connect()
        db.upgrade(conn)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST)
        self.assertEqual(rolls.get(conn, V1_ROLL).keywords, ["CITY"])
        self.assertEqual(list(self.backups.iterdir()), copies)  # nothing left to do

    def test_wal_transition_waits_for_reader_to_release(self):
        busy = threading.Event()
        errors = []

        class ObservedConnection(sqlite3.Connection):
            def execute(self, sql, *args):
                try:
                    return super().execute(sql, *args)
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                        busy.set()
                    raise

        def open_connection(path, mode):
            return sqlite3.connect(
                path, isolation_level=None, timeout=0, factory=ObservedConnection
            )

        reader = sqlite3.connect(db.db_path(self.archive))
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM films").fetchall()

        def migrate():
            try:
                db.connect(self.archive).close()
            except Exception as exc:
                errors.append(exc)

        try:
            with patch.object(db, "_open", open_connection):
                thread = threading.Thread(target=migrate)
                thread.start()
                try:
                    self.assertTrue(
                        busy.wait(2), "Reader should block the WAL transition"
                    )
                finally:
                    reader.rollback()
                    thread.join(6)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
        finally:
            reader.close()

    def test_a_failed_migration_leaves_version_1(self):
        conn = sqlite3.connect(db.db_path(self.archive))
        conn.execute("ALTER TABLE films ADD COLUMN iso INTEGER")  # 0002 cannot apply
        conn.commit()
        conn.close()
        with self.assertRaises(sqlite3.OperationalError):
            db.connect(self.archive)
        with sqlite3.connect(db.db_path(self.archive)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
            columns = [row[1] for row in conn.execute("PRAGMA table_info(films)")]
            self.assertNotIn("format", columns)

    def test_new_archive_starts_at_the_latest_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            archive_db.create_archive(archive)
            conn = db.connect(archive)
            self.addCleanup(conn.close)
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST
            )
            self.assertFalse((archive / ".roll" / "backups").exists())


class FilmTests(ArchiveCase):
    def test_check_validates_iso_and_format(self):
        self.assertEqual(
            films.check(" Kodak Portra ", "400", "4x5"),
            ("Kodak Portra", (400, 400), "4×5"),
        )
        for iso in (0, -100, "1.5", "abc", "", None):
            with self.subTest(iso=iso), self.assertRaises(ValueError):
                films.check("Portra", iso, "120")
        for format in ("6x6", "", None, "35 mm"):
            with self.subTest(format=format), self.assertRaises(ValueError):
                films.check("Portra", 400, format)
        with self.assertRaises(ValueError):
            films.check("Portra · 400", 400, "120")
        rolls.create(self.conn, film="Old", camera="F3", loaded_at="2025-01-01")
        with self.assertRaises(ValueError):
            dictionaries.rename(self.conn, "films", "Old", "Old · ISO 400")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO films (name, iso_min, iso_max, key) VALUES ('Bad', 0, 0, 'bad')"
            )

    def test_name_iso_and_format_make_one_film(self):
        medium = rolls.create(
            self.conn,
            film=films.pick(self.conn, "Kodak Portra", 400, "120"),
            camera="Mamiya",
            loaded_at="2025-06-01",
        )
        small = rolls.create(
            self.conn,
            film=films.pick(self.conn, "kodak portra", "400", "35mm"),
            camera="F3",
            loaded_at="2025-06-02",
        )
        self.assertEqual(medium.film, "Kodak Portra · ISO 400 · 120")
        self.assertEqual(small.film, "kodak portra · ISO 400 · 35mm")
        again = films.pick(self.conn, "KODAK PORTRA · iso 400 · 120")
        self.assertEqual(
            rolls.create(
                self.conn, film=again, camera="M", loaded_at="2025-06-03"
            ).film,
            medium.film,
        )
        self.assertEqual(len(films.items(self.conn)), 2)

    def test_a_new_film_needs_details_and_is_stored_only_with_its_roll(self):
        with self.assertRaises(ValueError):
            films.pick(self.conn, "Ektar")
        picked = films.pick(self.conn, "Ektar", 100, "120")
        with self.assertRaises(ValueError):
            rolls.create(self.conn, film=picked, camera="F3", loaded_at="June")
        self.assertEqual(films.items(self.conn), [])
        stock.add(self.conn, picked, 2)
        self.assertEqual(films.labels(self.conn), ["Ektar · ISO 100 · 120"])

    def test_search_finds_a_film_by_name_or_label(self):
        rolls.create(
            self.conn,
            film=films.pick(self.conn, "Portra", 400, "120"),
            camera="F3",
            loaded_at="2025-06-01",
        )
        for value in ("portra", "Portra · ISO 400 · 120"):
            with self.subTest(value):
                found = select_rolls([self.archive], films=[value])
                self.assertEqual([r.film for _, r in found], ["Portra · ISO 400 · 120"])
        self.assertEqual(select_rolls([self.archive], films=["Portra · ISO 100"]), [])

    def test_export_and_import_keep_iso_and_format(self):
        stock.add(self.conn, films.pick(self.conn, "Portra", 400, "120"), 1)
        rolls.create(
            self.conn, film="Old name only", camera="F3", loaded_at="2025-01-01"
        )
        exported = archive_db.export_archive(self.archive)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            archive_db.create_archive(target)
            archive_db.import_archive(target, exported)
            restored = db.connect(target)
            self.addCleanup(restored.close)
            self.assertEqual(
                [(f["name"], f["iso"], f["format"]) for f in films.items(restored)],
                [("Old name only", None, None), ("Portra", "400", "120")],
            )


class FilmWebTests(ArchiveCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(
            create_app(self.archive, 8000), base_url="http://127.0.0.1:8000"
        )
        self.addCleanup(self.client.close)

    def post(self, path, **data):
        return self.client.post(
            "/api/" + path,
            json=data,
            headers={"Origin": "http://127.0.0.1:8000", "X-Roll": "1"},
        )

    def test_forms_create_or_reuse_a_film(self):
        roll = dict(camera="F3", loaded_at="2025-06-02")
        missing = self.post("rolls", film="Ektar", **roll)
        self.assertEqual(missing.status_code, 400)
        self.assertIn("ISO and format", missing.json()["detail"])
        for iso, format in ((0, "120"), ("abc", "120"), (100, "6x6")):
            with self.subTest(iso=iso, format=format):
                bad = self.post(
                    "stock", film="Ektar", film_iso=iso, film_format=format, quantity=1
                )
                self.assertEqual(bad.status_code, 400)
        self.assertEqual(films.items(self.conn), [])

        made = self.post(
            "stock", film="Ektar", film_iso="100", film_format="120", quantity=1
        ).json()
        self.assertEqual(made["films"][0]["label"], "Ektar · ISO 100 · 120")
        self.assertEqual(made["formats"], list(films.FORMATS))
        reused = self.post("rolls", film="ektar · iso 100 · 120", **roll).json()
        self.assertEqual(reused["film"], "Ektar · ISO 100 · 120")
        edited = self.post(
            f"rolls/{reused['id']}", film="Gold", film_iso=200, film_format="35mm"
        ).json()
        self.assertEqual(edited["film"], "Gold · ISO 200 · 35mm")
        self.assertEqual(len(films.items(self.conn)), 2)
        self.assertEqual(
            dictionaries.values(self.conn, "films"),
            ["Ektar · ISO 100 · 120", "Gold · ISO 200 · 35mm"],
        )


if __name__ == "__main__":
    unittest.main()
