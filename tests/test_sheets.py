import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from roll.app.archive import sheets
from roll.app.archive.sheet_watch import sync_sheets
from roll.app.workspace import db, rolls
from roll.filesystem import SHEET_NAME, count_photo_files
from tests.tiff_fixtures import linear_profile, write_tiff


class SheetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / ".roll").mkdir()
        db.create(db.db_path(self.root)).close()
        self.conn = db.connect(self.root)
        self.addCleanup(self.conn.close)
        self.folder = self.root / "2026/12-14-a1b2c3"
        self.roll = self.link(self.folder)
        self.out = self.folder / SHEET_NAME
        self.errors = []

    def link(self, folder, status="archived"):
        folder.mkdir(parents=True, exist_ok=True)
        return rolls.create(
            self.conn,
            film="Gold",
            camera="F3",
            loaded_at="2026-12-14",
            status=status,
            scans_dir=folder.relative_to(self.root).as_posix(),
        ).id

    def set_status(self, status):
        # Tests may go back to loaded, which the service does not allow.
        self.conn.execute(
            "UPDATE rolls SET status = ? WHERE id = ?", (status, self.roll)
        )

    def photo(self, name="1.jpg", color="red"):
        path = self.folder / name
        Image.new("RGB", (90, 60), color).save(path)
        return path

    def run_sync(self, **kwargs):
        return list(
            sync_sheets(
                [self.root],
                warn=lambda *a: self.errors.append(a),
                debounce=0,
                interval=0,
                **kwargs,
            )
        )

    def test_rows_and_originals(self):
        originals = {}
        for n, rows in [(1, 1), (24, 4), (36, 6), (37, 7)]:
            for i in range(len(originals), n):
                path = self.photo(f"{i}.jpg")
                originals[path] = path.read_bytes()
            self.assertEqual(self.run_sync(), [self.folder])
            with Image.open(self.out) as sheet:
                self.assertEqual(sheet.format, "JPEG")
                self.assertEqual(sheet.size, (2978, 80 + 370 * rows))
            self.assertEqual(count_photo_files(self.folder), n)
            self.assertEqual(self.run_sync(), [])
        self.assertEqual(originals, {p: p.read_bytes() for p in originals})
        self.assertFalse(self.errors)

    def test_mixed_sources(self):
        for name in [
            "10.JpG",
            "2.JPEG",
            "3.tif",
            "5.TIFF",
            "1.PNG",
            ".hidden.jpg",
            "~temp.jpg",
        ]:
            self.photo(name)
        (self.folder / "4.jpg").write_bytes(b"bad")
        self.assertEqual(self.run_sync(), [self.folder])
        self.assertEqual(
            [p.name for p, _ in sheets.sources(self.folder)],
            ["1.PNG", "2.JPEG", "3.tif", "4.jpg", "5.TIFF", "10.JpG"],
        )
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(self.run_sync(), [])

    def test_orientation(self):
        path = self.photo()
        self.assertEqual(sheets.thumbnail(path, (60, 60)).size, (60, 40))
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (90, 60)).save(path, exif=exif)
        self.assertEqual(sheets.thumbnail(path, (60, 60)).size, (40, 60))
        Image.new("RGB", (60, 90)).save(path)
        self.assertEqual(sheets.thumbnail(path, (60, 60)).size, (40, 60))

    def test_updates(self):
        self.assertEqual(self.run_sync(), [])
        path = self.photo()
        self.assertEqual(self.run_sync(), [self.folder])
        before = self.out.stat().st_mtime_ns
        self.assertEqual(self.run_sync(), [])
        self.assertEqual(before, self.out.stat().st_mtime_ns)
        self.assertEqual(self.run_sync(force=True), [self.folder])
        old = path.stat()
        self.photo(color="blue")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.run_sync(), [self.folder])
        path = path.rename(self.folder / "new.jpg")
        self.assertEqual(self.run_sync(), [self.folder])
        rolls.update(self.conn, self.roll, camera="F4")
        self.assertEqual(self.run_sync(), [self.folder])
        rolls.add_terms(self.conn, self.roll, "keywords", ["X"])
        self.assertEqual(self.run_sync(), [])
        self.out.unlink()
        self.assertEqual(self.run_sync(), [self.folder])
        path.unlink()
        self.assertEqual(self.run_sync(), [self.folder])
        self.assertFalse(self.out.exists())

    def test_unowned(self):
        self.out.write_bytes(b"user")
        self.run_sync()
        self.photo()
        self.run_sync(force=True)
        self.assertEqual(self.out.read_bytes(), b"user")
        self.assertIsInstance(self.errors[-1][1], FileExistsError)

    def test_write_failure(self):
        self.photo()
        self.run_sync()
        old = self.out.read_bytes()
        self.photo("2.jpg")
        with patch.object(sheets.os, "replace", side_effect=OSError("full")):
            self.assertEqual(self.run_sync(), [])
        self.assertEqual(old, self.out.read_bytes())
        self.assertEqual(len(list(self.folder.iterdir())), 3)  # no temp file left
        self.assertTrue(self.errors)

    def test_watch_batch(self):
        tick = 0

        def advance(_):
            nonlocal tick
            tick += 1
            if tick < 5:
                self.photo(f"{tick}.jpg")
            elif tick == 5:
                self.photo("4.jpg", "blue")
            elif tick == 12:
                raise KeyboardInterrupt

        with (
            patch("time.sleep", advance),
            patch("time.monotonic", lambda: tick),
            patch.object(sheets, "render", wraps=sheets.render) as render,
        ):
            with self.assertRaises(KeyboardInterrupt):
                list(sync_sheets([self.root], warn=self.fail, watch=True, debounce=2))
            render.assert_called_once()
            self.assertEqual(len(render.call_args.args[0].photos), 4)

    def test_watch_recovers_missing_sheet_immediately(self):
        self.photo()
        watch = sync_sheets(
            [self.root], watch=True, warn=self.fail, debounce=0, interval=0
        )
        with patch(
            "time.sleep", side_effect=[None] * 4 + [AssertionError("no update")]
        ):
            self.assertEqual(next(watch), self.folder)
            self.out.unlink()
            self.assertEqual(next(watch), self.folder)

    def test_lock_and_other_rolls(self):
        import fcntl

        self.photo()
        other = self.folder.with_name("other")
        self.link(other)
        self.photo(other / "2.jpg")
        lock = os.open(self.folder, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.run_sync(), [other])
            self.assertIsInstance(self.errors[-1][1], BlockingIOError)
        finally:
            os.close(lock)
        self.assertEqual(self.run_sync(selected=self.folder), [self.folder])

    def test_grayscale_tiff(self):
        path = self.folder / "scan.tiff"
        Image.new("I;16", (20, 30), 32768).save(path)
        self.assertEqual(
            sheets.thumbnail(path, (20, 30)).getpixel((0, 0)), (127, 127, 127)
        )

    def test_tiff_profiles_are_converted_to_srgb(self):
        linear = linear_profile()
        rgb8 = self.folder / "rgb8.tif"
        Image.new("RGB", (30, 20), (128, 128, 128)).save(rgb8, icc_profile=linear)
        rgb16 = self.folder / "rgb16.tif"
        write_tiff(
            rgb16,
            width=30,
            height=20,
            bits=16,
            order=">",
            compression=8,
            icc=linear,
            pixels=[[32896] * 3] * 600,
        )
        untagged = self.folder / "untagged.tif"
        Image.new("RGB", (30, 20), (128, 128, 128)).save(untagged)
        broken = self.folder / "broken.tif"
        Image.new("RGB", (30, 20), (128, 128, 128)).save(broken, icc_profile=b"x" * 200)
        gray = self.folder / "gray.tif"
        Image.new("L", (30, 20), 128).save(
            gray, icc_profile=linear
        )  # an RGB profile on grey
        cmyk = self.folder / "cmyk.tif"
        Image.new("CMYK", (30, 20), (255, 0, 0, 0)).save(cmyk)
        pixel = {
            p.stem: sheets.thumbnail(p, (480, 320)).getpixel((5, 5))
            for p in self.folder.glob("*.tif")
        }
        for name in ("rgb8", "rgb16"):
            self.assertTrue(
                all(abs(v - 188) <= 2 for v in pixel[name]), (name, pixel[name])
            )
        self.assertEqual(pixel["untagged"], (128, 128, 128))
        self.assertEqual(pixel["broken"], (128, 128, 128))
        self.assertEqual(pixel["gray"], (128, 128, 128))
        self.assertEqual(pixel["cmyk"], (0, 255, 255))

    def test_decompression_bomb_check_stays_on(self):
        self.assertEqual(Image.MAX_IMAGE_PIXELS, 89478485)
        path = self.folder / "huge.tif"
        Image.new("L", (40, 40)).save(path)
        with (
            patch.object(Image, "MAX_IMAGE_PIXELS", 100),
            self.assertRaises(Image.DecompressionBombError),
        ):
            sheets.thumbnail(path, (480, 320))

    def test_later_stages_only_and_bad_files(self):
        self.photo()
        for status in ("loaded", "failed"):
            self.set_status(status)
            self.assertEqual(self.run_sync(), [])
        for status in ("processing", "archived"):
            with self.subTest(status):
                self.out.unlink(missing_ok=True)
                self.set_status(status)
                self.assertEqual(self.run_sync(), [self.folder])
                self.assertEqual(rolls.get(self.conn, self.roll).status, status)
        old = self.out.read_bytes()
        (self.folder / "1.jpg").write_bytes(b"truncated")
        self.assertEqual(self.run_sync(), [])
        self.assertEqual(self.out.read_bytes(), old)

    def test_change_during_render_retries_with_latest_scans(self):
        self.photo()
        render = sheets.render
        attempts = []

        def copy_during_render(state, settings, warn):
            attempts.append(len(state.photos))
            if len(attempts) == 1:
                self.photo("2.jpg")
            return render(state, settings, warn)

        with patch.object(sheets, "render", copy_during_render):
            self.assertEqual(self.run_sync(), [self.folder])
        self.assertEqual(attempts, [1, 2])
        self.assertTrue(self.out.exists())
        self.assertEqual(self.run_sync(), [])
        self.assertFalse(self.errors)

    def test_startup_defers_busy_roll_but_updates_stable_roll(self):
        from roll.app.archive import sheet_cli

        self.photo()
        other = self.folder.with_name("stable")
        self.link(other)
        self.photo(other / "1.jpg")
        now = 0

        def copy(seconds):
            nonlocal now
            now += seconds
            self.assertLessEqual(now, 1)
            self.photo(f"copy-{now}.jpg")

        with (
            patch.object(sheet_cli, "load_config") as config,
            patch("time.sleep", copy),
            patch("time.monotonic", lambda: now),
        ):
            config.return_value.archives = [self.root]
            sheet_cli.startup()
        self.assertFalse(self.out.exists())
        self.assertTrue((other / SHEET_NAME).exists())
        self.assertEqual(self.run_sync(), [self.folder])

    def test_transient_read_failure_retries_without_file_changes(self):
        from roll.app.archive import sheet_cli

        first = self.photo()
        second = self.photo("2.jpg")
        with (
            patch.object(sheet_cli, "load_config") as config,
            patch("time.sleep"),
            patch("time.monotonic", side_effect=[0, 1]),
            patch.object(
                sheets,
                "thumbnail",
                side_effect=[sheets.thumbnail(first, (480, 320)), OSError("busy")],
            ),
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            config.return_value.archives = [self.root]
            sheet_cli.startup()
            self.assertIn(str(second), stderr.getvalue())
        self.assertEqual(self.run_sync(), [self.folder])
        self.assertEqual(self.run_sync(), [])

    def test_bad_scan_preserves_previous_complete_sheet(self):
        self.photo()
        self.run_sync()
        old = self.out.read_bytes()
        (self.folder / "2.jpg").write_bytes(b"bad")
        self.assertEqual(self.run_sync(), [])
        self.assertEqual(self.out.read_bytes(), old)
        self.assertEqual(len(self.errors), 1)

    def test_watch_does_not_loop_on_incomplete_preview(self):
        self.photo()
        broken = self.folder / "2.jpg"
        broken.write_bytes(b"bad")
        watch = sync_sheets(
            [self.root],
            watch=True,
            debounce=0,
            interval=0,
            warn=lambda *args: self.errors.append(args),
        )
        with patch("time.sleep", side_effect=[None] * 5 + [KeyboardInterrupt]):
            self.assertEqual(next(watch), self.folder)
            with Image.open(self.out) as image:
                self.assertEqual(image.info["comment"], sheets.INCOMPLETE)
            with self.assertRaises(KeyboardInterrupt):
                next(watch)
        self.assertEqual(len(self.errors), 1)
