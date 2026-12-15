import sqlite3
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import typer

from roll.app.workspace import archive_db, db, dictionaries, rolls, stock
from roll.app.workspace.archive_db import LegacyArchive
from roll.helpers.guards import require_ready
from tests.support import scan

KYOTO = """status = "processed"
film = "Kodak Gold 200"
camera = "F3"
loaded_at = "2025.06.02"
keywords = ["city", "night"]
features = []
name = "Kyoto"
# a comment the migration must not touch
shot_on = 2025-06-03
score = 4.5
[lab]
name = "Lab"
when = 2025-07-01T10:00:00+02:00
"""
WINTER = """status = "loaded"
film = "HP5"
camera = "Leica M6"
loaded_at = 2024-12-24
features = ["push +1"]
keywords = []
"""


def legacy_archive(root: Path) -> Path:
    archive = root / "archive"
    workspace = archive / ".roll"
    (workspace / "vocabulary").mkdir(parents=True)
    (workspace / "config.toml").write_text(f'archive = "{archive}"\n')
    (workspace / "stock.toml").write_text(
        '[[items]]\nfilm = "Kodak Gold 200"\nquantity = 3\n'
    )
    vocabulary = {
        "films": "Kodak Gold 200\nkodak gold 200\nUnused Film\n",
        "cameras": "",
        "features": "",
        "keywords": "CITY\n",
    }
    for kind, text in vocabulary.items():
        (workspace / "vocabulary" / f"{kind}.txt").write_text(text)
    for folder, text in [("2025/06-02", KYOTO), ("2024/12-24", WINTER)]:
        (archive / folder).mkdir(parents=True)
        (archive / folder / "roll.toml").write_text(text)
    scan(archive / "2025/06-02/01.jpg")
    return archive


def snapshot(path: Path) -> dict:
    return {
        p.relative_to(path).as_posix(): (
            p.is_dir(),
            None if p.is_dir() else p.read_bytes(),
            p.stat().st_mtime_ns,
        )
        for p in path.rglob("*")
    }


def roll_ids(archive: Path) -> list[str]:
    conn = db.connect(archive)
    try:
        return sorted(roll.id for roll in rolls.list_all(conn))
    finally:
        conn.close()


def run_together(*actions):
    barrier, results = threading.Barrier(len(actions)), [None] * len(actions)

    def run(index, action):
        barrier.wait()
        try:
            results[index] = action()
        except Exception as exc:  # compared in the main thread
            results[index] = exc

    threads = [threading.Thread(target=run, args=item) for item in enumerate(actions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()


class InitTests(TempCase):
    def test_first_init_repeat_and_retry_after_a_failure(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.assertEqual(archive_db.state(archive), "missing")
        self.assertTrue(archive_db.create_archive(archive))
        self.assertEqual(archive_db.state(archive), "ready")
        self.assertFalse(archive_db.create_archive(archive))

        other = self.root / "other"
        (other / ".roll").mkdir(parents=True)
        (other / ".roll/archive.lock").touch()
        (other / ".roll/roll.db.tmp").write_bytes(b"left by a process that died")
        self.assertEqual(archive_db.state(other), "missing")
        with self.assertRaises(ValueError):  # nothing to migrate: points to rl init
            archive_db.migrate(other)
        self.assertTrue(archive_db.create_archive(other))
        self.assertEqual(roll_ids(other), [])
        self.assertFalse((other / ".roll/roll.db.tmp").exists())

    def test_init_refuses_a_legacy_archive(self):
        archive = legacy_archive(self.root)
        with self.assertRaises(LegacyArchive):
            archive_db.create_archive(archive)
        self.assertFalse(db.db_path(archive).exists())

    def test_every_legacy_marker_is_recognized(self):
        for marker in ["stock.toml", "vocabulary", "config.toml", "roll"]:
            with self.subTest(marker):
                archive = self.root / marker
                (archive / ".roll").mkdir(parents=True)
                if marker == "vocabulary":
                    (archive / ".roll/vocabulary").mkdir()
                elif marker == "roll":
                    (archive / "2025/06-02").mkdir(parents=True)
                    (archive / "2025/06-02/roll.toml").write_text(WINTER)
                else:
                    (archive / ".roll" / marker).write_text("")
                self.assertEqual(archive_db.state(archive), "legacy")

    def test_entry_check_stops_legacy_and_missing_archives(self):
        archive = legacy_archive(self.root)
        empty = self.root / "empty"
        empty.mkdir()
        for path in [archive, empty]:
            with self.subTest(path.name), self.assertRaises(typer.Exit):
                require_ready(path)
        archive_db.create_archive(empty)
        self.assertEqual(require_ready(empty), empty)


class MigrationTests(TempCase):
    def setUp(self):
        super().setUp()
        self.archive = legacy_archive(self.root)

    def test_dry_run_reports_and_leaves_the_archive_unchanged(self):
        before = snapshot(self.archive)
        report = archive_db.migrate(self.archive, dry_run=True)
        self.assertEqual(report.status, "dry_run", report.errors)
        self.assertEqual((report.counts["rolls"], report.counts["stock"]), (2, 1))
        self.assertTrue(any("2025.06.02" in line for line in report.notices))
        self.assertTrue(any("kodak gold 200" in line for line in report.notices))
        self.assertEqual(snapshot(self.archive), before)

    def test_migration_keeps_values_types_and_toml_files(self):
        before = {p: p.read_bytes() for p in self.archive.rglob("*") if p.is_file()}
        self.assertEqual(archive_db.migrate(self.archive).status, "migrated")
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)

        conn = db.connect(self.archive)
        self.addCleanup(conn.close)
        kyoto, winter = rolls.list_all(conn)
        self.assertEqual(
            (kyoto.name, kyoto.loaded_at, kyoto.scans_dir, kyoto.keywords),
            ("Kyoto", "2025-06-02", "2025/06-02", ["CITY", "NIGHT"]),
        )
        self.assertEqual(
            tomllib.loads(kyoto.extra),
            {
                k: v
                for k, v in tomllib.loads(KYOTO).items()
                if k in ("shot_on", "score", "lab")
            },
        )
        self.assertEqual(
            (winter.status, winter.loaded_at, winter.features),
            ("loaded", "2024-12-24", ["push +1"]),
        )
        self.assertEqual(
            dictionaries.values(conn, "films"), ["HP5", "Kodak Gold 200", "Unused Film"]
        )
        self.assertEqual(
            [(i.film, i.quantity) for i in stock.items(conn)], [("Kodak Gold 200", 3)]
        )

    def test_second_migration_writes_nothing_and_keeps_uuids(self):
        archive_db.migrate(self.archive)
        ids = roll_ids(self.archive)
        database = db.db_path(self.archive).read_bytes()
        for dry_run in [False, True]:
            with self.subTest(dry_run=dry_run):
                self.assertEqual(
                    archive_db.migrate(self.archive, dry_run).status, "already"
                )
        self.assertEqual(roll_ids(self.archive), ids)
        self.assertEqual(db.db_path(self.archive).read_bytes(), database)

    def test_errors_block_the_migration(self):
        (self.archive / "2023/01-01").mkdir(parents=True)
        (self.archive / "2023/01-01/roll.toml").write_text(
            'status = "lost"\nfilm = "X"\n'
        )
        for dry_run in [True, False]:
            with self.subTest(dry_run=dry_run):
                report = archive_db.migrate(self.archive, dry_run)
                self.assertEqual(report.status, "blocked")
                self.assertTrue(any("status" in line for line in report.errors))
                self.assertTrue(any("loaded_at" in line for line in report.errors))
        self.assertEqual(
            sorted(p.name for p in (self.archive / ".roll").iterdir()),
            ["archive.lock", "config.toml", "stock.toml", "vocabulary"],
        )

    def test_archive_with_only_stock_migrates(self):
        archive = self.root / "stock-only"
        (archive / ".roll").mkdir(parents=True)
        (archive / ".roll/stock.toml").write_text(
            '[[items]]\nfilm = "HP5"\nquantity = 2\n'
        )
        self.assertEqual(archive_db.migrate(archive).status, "migrated")
        self.assertEqual(roll_ids(archive), [])

    def test_parallel_migrations_publish_once(self):
        results = run_together(
            lambda: archive_db.migrate(self.archive),
            lambda: archive_db.migrate(self.archive),
        )
        self.assertEqual(sorted(r.status for r in results), ["already", "migrated"])
        self.assertEqual(len(roll_ids(self.archive)), 2)

    def test_parallel_init_never_replaces_the_migrated_database(self):
        results = run_together(
            lambda: archive_db.migrate(self.archive),
            lambda: archive_db.create_archive(self.archive),
        )
        self.assertEqual(results[0].status, "migrated")
        self.assertTrue(
            results[1] is False or isinstance(results[1], LegacyArchive), results[1]
        )
        self.assertEqual(len(roll_ids(self.archive)), 2)


class ExportImportTests(TempCase):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source"
        self.source.mkdir()
        archive_db.create_archive(self.source)
        conn = db.connect(self.source)
        self.addCleanup(conn.close)
        stock.add(conn, "Kodak Gold 200", 3)
        stock.add(conn, "Kodak Gold 200", 1, "Expired in 2022")
        dictionaries.ensure(conn, "cameras", "Unused camera")
        rolls.create(
            conn,
            film="Ильфорд HP5",
            camera="F3",
            loaded_at="2025-06-02",
            status="processed",
            name="Киото",
            comment="Rainy",
            keywords=["city"],
            features=["push +1"],
            scans_dir="2025/06-02",
            extra="shot_on = 2025-06-03\nscore = 4.5\ntags = [1, 2]\n[lab]\nwhen = 2025-07-01T10:00:00+02:00\n",
        )
        rolls.create(conn, film="Gold", camera="F3", loaded_at="2024-01-01")
        self.conn = conn

    def test_export_then_import_restores_metadata(self):
        exported = archive_db.export_archive(self.source)
        target = self.root / "target"
        target.mkdir()
        archive_db.create_archive(target)
        self.assertEqual(archive_db.import_archive(target, exported), 2)

        restored = db.connect(target)
        self.addCleanup(restored.close)
        for before, after in zip(
            rolls.list_all(self.conn), rolls.list_all(restored), strict=True
        ):
            self.assertEqual(
                before.__dict__ | {"extra": None}, after.__dict__ | {"extra": None}
            )
            self.assertEqual(tomllib.loads(before.extra), tomllib.loads(after.extra))
        self.assertEqual(
            [(i.film, i.quantity, i.comment) for i in stock.items(restored)],
            [("Kodak Gold 200", 3, None), ("Kodak Gold 200", 1, "Expired in 2022")],
        )
        for kind in ("films", "cameras", "keywords", "features"):
            self.assertEqual(
                dictionaries.values(restored, kind),
                dictionaries.values(self.conn, kind),
            )
        with self.assertRaises(ValueError):
            archive_db.import_archive(target, exported)

    def test_import_rejects_broken_exports(self):
        target = self.root / "target"
        target.mkdir()
        archive_db.create_archive(target)

        exported = archive_db.export_archive(self.source, self.root / "counts")
        (exported / "vocabulary/films.txt").write_text("")
        escape = archive_db.export_archive(self.source, self.root / "escape")
        roll_file = next(
            p for p in (escape / "rolls").iterdir() if "2025/06-02" in p.read_text()
        )
        roll_file.write_text(roll_file.read_text().replace("2025/06-02", "../outside"))
        for folder in [exported, escape]:
            with self.subTest(folder.name), self.assertRaises(ValueError):
                archive_db.import_archive(target, folder)
        self.assertEqual(roll_ids(target), [])

    def test_export_is_one_snapshot(self):
        list_all = rolls.list_all

        def load_meanwhile(conn):
            found = list_all(conn)
            other = db.connect(self.source)
            self.addCleanup(other.close)
            item = stock.items(other)[0]
            rolls.load_from_stock(other, item.id, camera="F3", loaded_at="2025-07-01")
            return found

        with patch.object(rolls, "list_all", load_meanwhile):
            exported = archive_db.export_archive(self.source)
        stock_file = tomllib.loads((exported / "stock.toml").read_text())
        self.assertEqual(len(list((exported / "rolls").iterdir())), 2)
        self.assertEqual(
            [i["quantity"] for i in stock_file["items"]], [3, 1]
        )  # the roll loaded meanwhile is in neither list

    def test_export_refuses_an_existing_folder(self):
        with self.assertRaises(ValueError):
            archive_db.export_archive(self.source, self.root)

    def test_backup_is_a_readable_copy(self):
        copy = archive_db.backup(self.source)
        self.assertEqual(copy.parent, self.source / ".roll/backups")
        conn = sqlite3.connect(copy)
        self.addCleanup(conn.close)
        self.assertEqual(len(rolls.list_all(conn)), 2)


if __name__ == "__main__":
    unittest.main()
