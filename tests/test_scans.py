import threading
import unittest
from unittest.mock import patch

from roll.app.workspace import db, rolls, scans
from roll.app.workspace.lock import ArchiveBusy, archive_lock
from tests.support import ArchiveCase, scan


class ScanFolderTests(ArchiveCase):
    def setUp(self):
        super().setUp()
        self.source = self.root / "scans"
        self.first = scan(self.source / "01.jpg", "red")
        scan(self.source / "02.jpg", "blue")

    def roll(self, **values):
        defaults = dict(film="Gold", camera="F3", loaded_at="2025-06-02")
        return rolls.create(self.conn, **{**defaults, **values})

    def folder_of(self, roll):
        return rolls.get(self.conn, roll.id).scans_dir

    def names(self, folder):
        return sorted(p.name for p in folder.iterdir())

    def tmp_entries(self):
        tmp = self.archive / scans.TMP
        return list(tmp.iterdir()) if tmp.exists() else []

    def test_ensure_folder_reserves_one_folder_per_roll_and_date(self):
        first, second = self.roll(), self.roll()
        folder = scans.ensure_folder(self.conn, self.archive, first.id)
        self.assertEqual(folder, self.archive / "2025/06-02")
        self.assertEqual(scans.ensure_folder(self.conn, self.archive, first.id), folder)
        self.assertEqual(
            scans.ensure_folder(self.conn, self.archive, second.id),
            self.archive / "2025/06-02-2",
        )
        folder.rmdir()
        self.assertEqual(scans.ensure_folder(self.conn, self.archive, first.id), folder)
        self.assertTrue(folder.is_dir())

    def test_ensure_folder_removes_the_folder_when_linking_fails(self):
        roll = self.roll()
        with patch.object(scans, "_link", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                scans.ensure_folder(self.conn, self.archive, roll.id)
        self.assertFalse((self.archive / "2025/06-02").exists())
        self.assertIsNone(self.folder_of(roll))

    def test_symlinked_year_is_refused_before_any_change(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.archive / "2025").symlink_to(elsewhere, target_is_directory=True)
        roll = self.roll()
        for name, action in [
            (
                "ensure_folder",
                lambda: scans.ensure_folder(self.conn, self.archive, roll.id),
            ),
            (
                "attach",
                lambda: scans.attach(self.conn, self.archive, roll.id, self.source),
            ),
        ]:
            with self.subTest(name), self.assertRaises(ValueError):
                action()
        self.assertIsNone(self.folder_of(roll))
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(self.tmp_entries(), [])

    def test_restoring_a_registered_folder_refuses_a_symlinked_year(self):
        roll = self.roll()
        folder = scans.ensure_folder(self.conn, self.archive, roll.id)
        folder.rmdir()
        (self.archive / "2025").rmdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.archive / "2025").symlink_to(elsewhere, target_is_directory=True)
        for name, action in [
            (
                "ensure_folder",
                lambda: scans.ensure_folder(self.conn, self.archive, roll.id),
            ),
            (
                "attach",
                lambda: scans.attach(self.conn, self.archive, roll.id, self.source),
            ),
        ]:
            with self.subTest(name), self.assertRaises(ValueError):
                action()
        self.assertEqual(self.folder_of(roll), "2025/06-02")
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM fs_moves").fetchone()[0], 0
        )

    def test_attach_copies_external_scans(self):
        roll = self.roll()
        original = self.first.read_bytes()
        folder = scans.attach(self.conn, self.archive, roll.id, self.source)
        self.assertEqual(folder, self.archive / "2025/06-02")
        self.assertEqual(self.folder_of(roll), "2025/06-02")
        self.assertEqual(self.names(folder), ["01.jpg", "02.jpg"])
        self.assertEqual((folder / "01.jpg").read_bytes(), original)
        self.assertEqual(self.first.read_bytes(), original)
        self.assertEqual(self.tmp_entries(), [])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM fs_moves").fetchone()[0], 0
        )

    def test_attach_rejects_a_set_that_belongs_to_another_roll(self):
        scans.attach(self.conn, self.archive, self.roll().id, self.source)
        other = self.roll()
        with self.assertRaises(ValueError):
            scans.attach(self.conn, self.archive, other.id, self.source)
        self.assertIsNone(self.folder_of(other))
        self.assertEqual(self.names(self.archive / "2025"), ["06-02"])

    def test_attach_links_an_unlinked_archive_folder_in_place(self):
        inside = self.archive / "2024/trip"
        inside.parent.mkdir()
        self.source.rename(inside)
        roll = self.roll()
        self.assertEqual(scans.attach(self.conn, self.archive, roll.id, inside), inside)
        self.assertEqual(self.folder_of(roll), "2024/trip")
        self.assertEqual(self.names(inside), ["01.jpg", "02.jpg"])
        with self.assertRaises(ValueError):
            scans.attach(self.conn, self.archive, self.roll().id, inside)

    def test_attach_refuses_nested_or_misplaced_archive_folders(self):
        nested = self.archive / "2024/trip"
        scan(nested / "01.jpg")
        scan(nested / "more/02.jpg", "green")
        misplaced = self.archive / "loose"
        scan(misplaced / "01.jpg", "white")
        for folder in [nested, misplaced, self.archive]:
            with self.subTest(folder.name), self.assertRaises(ValueError):
                scans.attach(self.conn, self.archive, self.roll().id, folder)

    def test_attach_adds_files_to_existing_scans(self):
        roll = self.roll()
        folder = scans.attach(self.conn, self.archive, roll.id, self.source)
        scan(self.source / "03.jpg", "green")
        scans.attach(self.conn, self.archive, roll.id, self.source)
        self.assertEqual(self.names(folder), ["01.jpg", "02.jpg", "03.jpg"])

        scan(self.source / "01.jpg", "black")
        scan(self.source / "04.jpg", "white")
        with self.assertRaises(ValueError):
            scans.attach(self.conn, self.archive, roll.id, self.source)
        self.assertEqual(self.names(folder), ["01.jpg", "02.jpg", "03.jpg"])
        self.assertEqual(self.tmp_entries(), [])

    def test_attach_fills_an_empty_folder_and_restores_a_missing_one(self):
        roll = self.roll()
        folder = scans.ensure_folder(self.conn, self.archive, roll.id)
        scans.attach(self.conn, self.archive, roll.id, self.source)
        self.assertEqual(self.names(folder), ["01.jpg", "02.jpg"])

        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        self.assertEqual(
            scans.attach(self.conn, self.archive, roll.id, self.source), folder
        )
        self.assertEqual(self.names(folder), ["01.jpg", "02.jpg"])

    def test_concurrent_attaches_to_one_roll_copy_once(self):
        roll = self.roll()
        barrier, errors = threading.Barrier(2), []

        def run():
            conn = db.connect(self.archive)  # connections stay in their thread
            barrier.wait()
            try:
                scans.attach(conn, self.archive, roll.id, self.source)
            except Exception as exc:  # report in the main thread
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.names(self.archive / "2025"), ["06-02"])
        self.assertEqual(self.names(self.archive / "2025/06-02"), ["01.jpg", "02.jpg"])
        self.assertEqual(self.tmp_entries(), [])


class MoveRecoveryTests(ArchiveCase):
    def setUp(self):
        super().setUp()
        self.roll = rolls.create(
            self.conn, film="Gold", camera="F3", loaded_at="2025-06-02"
        )
        self.src = self.archive / "2025/old"
        self.dst = self.archive / "2025/06-02"

    def begin(self, files=True):
        self.src.mkdir(parents=True)
        if files:
            scan(self.src / "01.jpg")
        self.dst.mkdir()
        scans.begin_move(self.conn, self.archive, self.roll.id, self.src, self.dst)

    def pending(self):
        return self.conn.execute("SELECT count(*) FROM fs_moves").fetchone()[0]

    def test_finish_move_follows_the_filesystem_state(self):
        def remove_dst():
            self.dst.rmdir()

        def rename():
            self.src.rename(self.dst)

        def fill_dst():
            scan(self.dst / "x.jpg")

        def lose_src():
            for path in self.src.iterdir():
                path.unlink()
            self.src.rmdir()

        def lose_both():
            lose_src()
            remove_dst()

        cases = [
            ("crash after transaction 1", True, None, True),
            ("reserved folder removed", True, remove_dst, True),
            ("crash after rename", True, rename, True),
            ("crash after moving an empty folder", False, rename, True),
            ("both folders have files", True, fill_dst, False),
            ("source lost", True, lose_src, False),
            ("both lost", True, lose_both, False),
        ]
        for name, files, change, done in cases:
            with self.subTest(name):
                self.begin(files)
                if change:
                    change()
                self.assertEqual(
                    scans.finish_move(self.conn, self.archive, self.roll.id), done
                )
                self.assertEqual(self.pending(), 0 if done else 1)
                if done:
                    self.assertFalse(self.src.exists())
                    self.assertEqual(
                        sorted(p.name for p in self.dst.iterdir()),
                        ["01.jpg"] if files else [],
                    )
                self.conn.execute("DELETE FROM fs_moves")
                for folder in [self.dst, self.src]:
                    for path in folder.iterdir() if folder.exists() else ():
                        path.unlink()
                    if folder.exists():
                        folder.rmdir()

    def test_unresolved_move_blocks_folder_operations(self):
        self.begin()
        scan(self.dst / "x.jpg")
        with self.assertRaises(ValueError):
            scans.ensure_folder(self.conn, self.archive, self.roll.id)
        self.assertEqual(len(scans.recover(self.conn, self.archive)), 1)

    def test_recover_finishes_moves_and_keeps_referenced_temporary_data(self):
        stage = self.archive / scans.TMP / "copy"
        scan(stage / "01.jpg")
        self.dst.parent.mkdir()
        self.dst.mkdir()
        scans.begin_move(self.conn, self.archive, self.roll.id, stage, self.dst)
        leftover = self.archive / scans.TMP / "leftover"
        scan(leftover / "01.jpg")

        self.assertEqual(scans.recover(self.conn, self.archive), [])
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["01.jpg"])
        self.assertEqual(list((self.archive / scans.TMP).iterdir()), [])

    def test_recover_reports_a_failed_move_and_continues(self):
        broken = rolls.create(
            self.conn, film="Gold", camera="F3", loaded_at="2025-06-01"
        )
        broken_stage = self.archive / scans.TMP / "broken"
        scan(broken_stage / "01.jpg")
        blocker = self.archive / "blocker"
        scans.begin_move(
            self.conn, self.archive, broken.id, broken_stage, blocker / "x"
        )
        blocker.write_text("a file where a folder is expected")

        stage = self.archive / scans.TMP / "good"
        scan(stage / "01.jpg")
        self.dst.parent.mkdir()
        self.dst.mkdir()
        scans.begin_move(self.conn, self.archive, self.roll.id, stage, self.dst)

        [failed] = scans.recover(self.conn, self.archive)
        self.assertEqual((failed.roll_id, failed.dst), (broken.id, "blocker/x"))
        self.assertTrue(failed.reason)
        self.assertTrue((broken_stage / "01.jpg").exists())
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["01.jpg"])
        self.assertEqual(self.pending(), 1)

    def test_recover_waits_for_a_running_folder_operation(self):
        stage = self.archive / scans.TMP / "copy-in-progress"
        scan(stage / "01.jpg")
        with archive_lock(self.archive), self.assertRaises(ArchiveBusy):
            scans.recover(self.connect(), self.archive, timeout=0.2)
        self.assertTrue((stage / "01.jpg").exists())
        scans.recover(self.conn, self.archive)
        self.assertFalse(stage.exists())


if __name__ == "__main__":
    unittest.main()
