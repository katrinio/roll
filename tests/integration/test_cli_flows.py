"""End-to-end CLI runs on a new and on a migrated archive. Nothing reads ~/.config/roll."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from roll.app.archive.normalize_cli import _photo_folders
from roll.app.workspace import db, rolls, scans, sheets, stock
from roll.cli import app
from roll.messages import set_language
from roll.web.server import create_app
from tests.support import ROOT, scan
from tests.unit.test_archive_db import legacy_archive

LEGACY_FILES = ("roll.toml", "stock.toml", "config.toml", ".txt")


class CliCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        home = self.root / "home"
        config_dir = home / ".config" / "roll"
        config_file = config_dir / "config.toml"
        patches = [
            patch("roll.app.config.CONFIG_DIR", config_dir),
            patch("roll.app.config.CONFIG_FILE", config_file),
            patch("roll.app.root_commands.CONFIG_DIR", config_dir),
            patch("roll.app.root_commands.CONFIG_FILE", config_file),
            patch("roll.app.diagnostics.diagnostics.CONFIG_FILE", config_file),
        ]
        for module in (
            "helpers.autocomplete",
            "app.flows.stock_edit",
            "app.flows.stock_lifecycle",
        ):
            patches.append(patch(f"roll.{module}.prompt", side_effect=self.answer))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir, os.getcwd())
        self.addCleanup(set_language, "en")
        set_language("en")
        self.answers = []

    def answer(self, text, *args, **kwargs):
        if "[Y/n]" in str(text):  # confirms a new dictionary value
            return "y"
        value = self.answers.pop(0)
        return value() if callable(value) else value

    def rl(self, *args, answers=(), input=None, code=0):
        self.answers = list(answers)
        result = CliRunner().invoke(app, list(args), input=input)
        self.assertEqual(
            result.exit_code, code, f"{result.output}\n{result.exception!r}"
        )
        self.assertEqual(self.answers, [], "unused answers")
        return result.output

    def connect(self, archive):
        conn = db.connect(archive)
        self.addCleanup(conn.close)
        return conn


class BrokenConfigTests(CliCase):
    def test_a_config_that_cannot_be_read_is_named_and_kept(self):
        archive = self.root / "archive"
        archive.mkdir()
        file = self.root / "home/.config/roll/config.toml"
        file.parent.mkdir(parents=True)
        for text, reason in (
            (f'archives = "{archive}"', "archives is a list of paths"),
            ('archives = ""', "archives is a list of paths"),
            ("archives = [1]", "archives is a list of paths"),
            ("archive = 1", "archives is a list of paths"),
            ("archives = [", "Invalid value"),
        ):
            file.write_text(text)
            for command in (
                ["status"],
                ["sheet"],
                ["config"],
                ["config", "lang", "RU"],
                ["init", str(archive)],
                ["doctor"],
                ["doctor", "--fix"],
            ):
                with self.subTest(text, command=command):
                    output = self.rl(*command, code=1)
                    self.assertIn(f"config: {file} ({reason}", output)
                    self.assertEqual(file.read_text(), text)
        self.assertEqual(list(archive.iterdir()), [])

    def test_the_single_archive_of_an_early_version_is_read(self):
        file = self.root / "home/.config/roll/config.toml"
        file.parent.mkdir(parents=True)
        file.write_text('archive = "/x/y"')
        self.assertIn("Archive: /x/y", self.rl("config"))


class NewArchiveTests(CliCase):
    def test_full_cycle_writes_only_the_database(self):
        archive = self.root / "archive"
        archive.mkdir()
        source = self.root / "card"
        scan(source / "01.jpg")
        self.rl("init", str(archive))

        # A new film: its ISO, then format 1 of the list (35mm).
        self.rl("stock", "add", answers=["Kodak Gold", "200", "1"], input="2\n")
        self.assertIn("Kodak Gold · ISO 200 · 35mm ×2", self.rl("stock", "list"))
        out = self.rl(
            "load",
            answers=["Kodak Gold · ISO 200 · 35mm", "F3", "", "city"],
            input="2025-06-02\n",
        )
        self.assertIn("rl scans", out)
        self.assertFalse((archive / "2025").exists())
        self.assertIn("Kodak Gold · ISO 200 · 35mm ×1", self.rl("stock", "list"))
        out = self.rl("status")
        self.assertIn("loaded 1", out)
        self.assertIn("without scans folder: 1", out)
        self.assertIn("Rolls without scans folder: 1", self.rl("doctor"))

        out = self.rl("scans", str(source), answers=["1"])
        folder = archive / "2025/06-02"
        self.assertIn(str(folder), out)
        self.assertEqual(
            (folder / "01.jpg").read_bytes(), (source / "01.jpg").read_bytes()
        )
        self.assertTrue((folder / "contact-sheet.jpg").is_file())
        # Scans with a complete sheet finish the roll.
        self.assertIn(str(folder), self.rl("search", "--status", "archived"))

        self.rl("tags", "add", answers=["1", "night"])
        self.rl("batch", "--year", "2025", "--add-feature", "push +1", input="y\n")
        out = self.rl("vocab")
        for value in ("NIGHT", "CITY", "F3", "push +1", "Kodak Gold · ISO 200 · 35mm"):
            self.assertIn(value, out)
        self.assertIn("Photos: 1", self.rl("scan"))
        self.assertIn("night", self.rl("search", "night").casefold())
        os.chdir(archive)
        self.assertIn("already normalized", self.rl("normalize").casefold())
        self.assertIn("no longer needed", self.rl("normalize", "--tags"))
        self.assertEqual(self.rl("doctor"), "OK\n")

        roll = rolls.list_all(self.connect(archive))[0]
        self.assertEqual(
            (roll.status, roll.keywords, roll.features, roll.scans_dir),
            ("archived", ["CITY", "NIGHT"], ["push +1"], "2025/06-02"),
        )
        rolls.create(
            self.connect(archive), film="HP5", camera="F3", loaded_at="2025-06-02"
        )  # the newest roll, listed first
        out = self.rl("scans", answers=["1"])
        self.assertIn(str(archive / "2025/06-02-2"), out)
        self.assertTrue((archive / "2025/06-02-2").is_dir())
        linked = {r.film: r.scans_dir for r in rolls.list_all(self.connect(archive))}
        self.assertEqual(
            linked,
            {"HP5": "2025/06-02-2", "Kodak Gold · ISO 200 · 35mm": "2025/06-02"},
        )

        written = [p.name for p in archive.rglob("*") if p.name.endswith(LEGACY_FILES)]
        self.assertEqual(written, [])


class MigratedArchiveTests(CliCase):
    def test_commands_use_sqlite_and_leave_toml_untouched(self):
        archive = legacy_archive(self.root)
        self.assertIn("rl migrate", self.rl("init", str(archive), code=1))
        self.assertIn("rl migrate", self.rl("status", code=1))
        self.rl("migrate")
        old = {
            p: p.read_bytes()
            for p in archive.rglob("*")
            if p.name.endswith(LEGACY_FILES)
        }
        self.assertEqual(len(old), 8)

        self.rl("stock", "process", answers=["1"])  # the only loaded roll: 2024/12-24
        out = self.rl("search", "--status", "processing")
        self.assertIn(str(archive / "2024/12-24"), out)
        self.assertIn(str(archive / "2025/06-02"), out)
        out = self.rl("status")
        self.assertIn("processing 2", out)
        self.assertIn("loaded 0", out)
        self.rl("tags", "add", answers=["2", "snow"])  # Kyoto comes first, by date
        self.assertIn(str(archive / "2024/12-24"), self.rl("search", "snow"))
        self.assertIn("Kodak Gold 200       ×3", self.rl("stock", "list"))
        self.assertIn("Unused Film", self.rl("vocab"))
        out = self.rl("doctor")
        self.assertIn("Old roll.toml files, kept and no longer read: 2", out)

        self.assertEqual(old, {p: p.read_bytes() for p in old})
        self.assertIn(
            'status = "loaded"', (archive / "2024/12-24/roll.toml").read_text()
        )


class DoctorTests(CliCase):
    def setUp(self):
        super().setUp()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.rl("init", str(self.archive))
        self.conn = self.connect(self.archive)

    def roll(self, **values):
        return rolls.create(self.conn, film="Gold", camera="F3", **values).id

    def pending_move(self, roll_id, dst):
        src = self.archive / ".roll/tmp" / roll_id
        scan(src / "01.jpg")
        scans.begin_move(self.conn, self.archive, roll_id, src, self.archive / dst)
        return src

    def test_folder_states_are_reported_apart(self):
        self.roll(loaded_at="2025-01-01")
        self.roll(loaded_at="2025-02-02", scans_dir="2025/02-02")
        moving = self.roll(loaded_at="2025-03-03")
        (self.archive / "2025/03-03").mkdir(parents=True)
        self.pending_move(moving, "2025/03-03")

        out = self.rl("doctor", code=1)
        self.assertIn("ERROR: 1\n  Unfinished folder move, run rl doctor --fix: ", out)
        self.assertIn(f".roll/tmp/{moving} -> 2025/03-03", out)
        self.assertIn("Linked scans folder is missing: 2025/02-02", out)
        self.assertIn("INFO: 1\n  Rolls without scans folder: 1", out)
        self.assertNotIn("missing: 2025/03-03", out)

    def test_folder_and_temp_warnings_without_fix_change_nothing(self):
        self.roll(loaded_at="2025-06-02", scans_dir="2025/06.02")
        (self.archive / "2025/06.02").mkdir(parents=True)
        (self.archive / "2025/07-01").mkdir()
        (self.archive / ".roll/tmp/junk").mkdir(parents=True)

        # SQLite may add its -wal and -shm files; nothing else may appear or go.
        def files():
            paths = self.archive.rglob("*")
            return sorted(p for p in paths if not p.name.startswith("roll.db-"))

        before = files()

        out = self.rl("doctor")  # warnings only: exit 0

        self.assertIn("Folder not named after loaded_at, run rl normalize: ", out)
        self.assertIn("2025/06.02 -> 2025-06-02", out)
        self.assertIn("Folder not linked to any roll: 2025/07-01", out)
        self.assertIn("Temporary data of an interrupted operation: .roll/tmp/junk", out)
        self.assertEqual(files(), before)

    def test_archives_without_a_usable_database_are_errors(self):
        legacy = legacy_archive(self.root / "old")
        bare = self.root / "bare"
        bare.mkdir()
        broken = self.root / "broken"
        (broken / ".roll").mkdir(parents=True)
        (broken / ".roll/roll.db").write_bytes(b"not a database")
        config = self.root / "home/.config/roll/config.toml"
        config.write_text(
            'lang = "EN"\narchives = [\n'
            + "".join(f'  "{a}",\n' for a in (self.archive, legacy, bare, broken))
            + "]\n"
        )

        out = self.rl("doctor", code=1)

        self.assertIn("rl migrate", out)
        self.assertIn("rl init", out)
        self.assertIn(f"Archive database cannot be read: {broken}", out)
        self.assertFalse((legacy / ".roll/roll.db").exists())
        self.assertFalse((bare / ".roll").exists())

    def test_fix_goes_on_after_a_broken_move_and_keeps_its_data(self):
        good = self.roll(loaded_at="2024-05-05")
        (self.archive / "2024/05-05").mkdir(parents=True)
        good_src = self.pending_move(good, "2024/05-05")
        broken = self.roll(loaded_at="2023-01-01")
        (self.archive / "2023").write_text("a file where the year folder should be")
        broken_src = self.pending_move(broken, "2023/01-01")
        (self.archive / ".roll/tmp/junk").mkdir()
        (self.archive / ".roll/roll.db.tmp").write_bytes(b"left by a dead init")

        out = self.rl("doctor", "--fix", code=1)

        self.assertIn(
            f"Folder move needs a person: .roll/tmp/{broken} -> 2023/01-01", out
        )
        self.assertTrue((self.archive / "2024/05-05/01.jpg").is_file())
        self.assertFalse(good_src.exists())
        self.assertTrue((broken_src / "01.jpg").is_file())
        rows = self.conn.execute("SELECT roll_id FROM fs_moves").fetchall()
        self.assertEqual(rows, [(broken,)])
        self.assertEqual(
            sorted(p.name for p in (self.archive / ".roll/tmp").iterdir()), [broken]
        )
        self.assertFalse((self.archive / ".roll/roll.db.tmp").exists())


class NormalizeTests(CliCase):
    def test_moves_misplaced_folders_and_updates_links(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.rl("init", str(archive))
        conn = self.connect(archive)
        values = dict(film="Gold", camera="F3", loaded_at="2025-06-02")
        rolls.create(conn, scans_dir="2025/06-02", **values)
        misplaced = rolls.create(conn, scans_dir="2025/06.02", **values).id
        scan(archive / "2025/06-02/01.jpg")
        scan(archive / "2025/06.02/02.jpg")
        unlinked = archive / "Фото"
        unlinked.mkdir()

        os.chdir(archive)
        self.rl("normalize", input="y\n")

        self.assertEqual(rolls.get(conn, misplaced).scans_dir, "2025/06-02-2")
        self.assertTrue((archive / "2025/06-02-2/02.jpg").is_file())
        self.assertFalse((archive / "2025/06.02").exists())
        self.assertEqual(_photo_folders(archive), [unlinked])  # linked years stay put
        unlinked.rmdir()
        out = self.rl("doctor")
        self.assertNotIn("Suspicious folder name", out)
        self.assertEqual(out, "OK\n")


if __name__ == "__main__":
    unittest.main()


class SheetCommandTests(CliCase):
    def test_sheet_for_a_folder_uses_database_metadata(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.rl("init", str(archive))
        folder = archive / "2025/06-02"
        scan(folder / "01.jpg")
        conn = self.connect(archive)
        roll = rolls.create(
            conn,
            film="Gold",
            camera="F3",
            loaded_at="2025-06-02",
            scans_dir="2025/06-02",
        )
        self.rl("sheet", str(folder), code=2)  # loaded rolls have no sheet
        self.assertFalse((folder / "contact-sheet.jpg").exists())
        rolls.set_status(conn, roll.id, "processing")
        rendered = []

        def render(state, *args):
            rendered.append(state.title)
            return real_render(state, *args)

        real_render = sheets.render
        with patch.object(sheets, "render", render):
            out = self.rl("sheet", str(folder), "--force")

        self.assertIn(str(folder), out)
        self.assertEqual(rendered, ["2025-06-02   /   Gold   /   F3"])
        self.assertTrue((folder / "contact-sheet.jpg").is_file())
        self.assertFalse((folder / "roll.toml").exists())
        self.assertEqual(rolls.get(conn, roll.id).status, "processing")


class CliToWebTests(CliCase):
    def web(self, archive):
        client = TestClient(create_app(archive, 8769), base_url="http://127.0.0.1:8769")
        self.addCleanup(client.close)
        return client

    def listed(self, client):
        return {roll["id"]: roll for roll in client.get("/api/rolls").json()["rolls"]}

    def test_new_archive(self):
        archive = self.root / "archive"
        archive.mkdir()
        source = self.root / "card"
        scan(source / "01.jpg")
        self.rl("init", str(archive))
        self.rl(
            "load",
            "--manual",
            answers=["HP5", "400", "1", "F3", "", ""],
            input="2025-06-02\n",
        )
        (roll_id,) = [roll.id for roll in rolls.list_all(self.connect(archive))]
        client = self.web(archive)
        shown = self.listed(client)[roll_id]
        self.assertEqual((shown["status"], shown["sheet"]), ("loaded", False))

        self.rl("stock", "process", answers=["1"])
        self.rl("scans", str(source), answers=["1"])
        self.rl("tags", "add", answers=["1", "night"])

        shown = self.listed(client)[roll_id]
        self.assertEqual(
            (shown["status"], shown["keywords"], shown["sheet"]),
            ("archived", ["NIGHT"], True),
        )
        image = client.get(f"/api/sheet/{roll_id}").content
        self.assertEqual(image, (archive / "2025/06-02/contact-sheet.jpg").read_bytes())

    def test_shelf_to_roll_card(self):
        archive = self.root / "archive"
        archive.mkdir()
        card = self.root / "card"
        scan(card / "01.jpg")
        self.rl("init", str(archive))
        client = self.web(archive)
        headers = {"Origin": "http://127.0.0.1:8769", "X-Roll": "1"}

        def post(url, /, **data):
            answer = client.post("/api/" + url, json=data, headers=headers)
            self.assertEqual(answer.status_code, 200, answer.text)
            return answer.json()

        post("stock", film="Color", film_iso=100, film_format="35mm", quantity=2)
        film = "Color · ISO 100 · 35mm"  # now an existing film: chosen by its label
        shelf = post("stock", film=film, quantity=1, comment="Expired 2022")
        expired = next(i for i in shelf["stock"] if i["comment"])
        roll = post(
            f"stock/{expired['id']}/load", camera="Pentax", loaded_at="2025-06-02"
        )
        self.assertEqual(roll["comment"], "Expired 2022")
        post("rolls/" + roll["id"], comment="Expired 2022, pushed +1")
        later = post(f"rolls/{roll['id']}/scans", path=str(card))

        self.assertEqual(later["id"], roll["id"])
        self.assertEqual((later["status"], later["sheet"]), ("archived", True))
        out = self.rl("stock", "list")
        self.assertIn("Color · ISO 100 · 35mm ×2", out)
        self.assertNotIn("Expired", out)
        out = self.rl("search", "pushed")
        self.assertIn("Camera: Pentax", out)
        self.assertIn("Note: Expired 2022, pushed +1", out)
        self.assertIn(str(archive / "2025/06-02"), out)
        (stored,) = rolls.list_all(self.connect(archive))
        self.assertEqual((stored.id, stored.status), (roll["id"], "archived"))

    def test_migrated_archive(self):
        archive = legacy_archive(self.root)
        self.rl("init", str(archive), code=1)
        self.rl("migrate")
        old = {
            p: p.read_bytes()
            for p in archive.rglob("*")
            if p.name.endswith(LEGACY_FILES)
        }
        self.rl("stock", "process", answers=["1"])  # 2024/12-24, the only loaded roll

        shown = {r["name"]: r for r in self.listed(self.web(archive)).values()}
        self.assertEqual(shown["2024-12-24"]["status"], "processing")
        self.assertEqual(shown["Kyoto"]["keywords"], ["CITY", "NIGHT"])
        self.assertIn(
            'status = "loaded"', (archive / "2024/12-24/roll.toml").read_text()
        )
        self.assertEqual(old, {p: p.read_bytes() for p in old})


# Kills the process at one step of a web import, as a power cut or kill -9 would.
CRASH = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from roll.app.workspace import db, scans

archive, source, step = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
conn = db.connect(archive)
with patch(step, side_effect=lambda *args, **kwargs: os._exit(9)):
    scans.import_new(
        conn, archive, source, film="Gold", camera="F3", loaded_at="2025-06-02"
    )
"""


class StaleStockChoiceTests(CliCase):
    def test_used_up_position_is_chosen_again(self):
        archive = self.root / "archive"
        archive.mkdir()
        self.rl("init", str(archive))
        stock.add(self.connect(archive), "Color 92", 1)

        def other_session():
            other = self.connect(archive)
            item = stock.items(other)[0]
            rolls.load_from_stock(other, item.id, camera="LC-A", loaded_at="2025-06-01")
            stock.add(other, "Purple", 1)
            return "F3"

        out = self.rl(
            "load",
            answers=["Color 92", other_session, "", "", "Purple"],
            input="2025-06-02\n",
        )
        self.assertIn("used up", out)
        self.assertIn("Purple               ×1", out)  # the current shelf, shown again
        loaded = {r.camera: r.film for r in rolls.list_all(self.connect(archive))}
        self.assertEqual(loaded, {"LC-A": "Color 92", "F3": "Purple"})
        self.assertEqual(stock.items(self.connect(archive)), [])


class ImportCrashTests(CliCase):
    def setUp(self):
        super().setUp()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.rl("init", str(self.archive))
        self.source = self.root / "card"
        scan(self.source / "01.jpg")
        self.conn = self.connect(self.archive)

    def crash_at(self, step):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        args = [sys.executable, "-c", CRASH, str(self.archive), str(self.source), step]
        self.assertEqual(subprocess.run(args, env=env).returncode, 9)

    def import_again(self):
        return scans.import_new(
            self.conn,
            self.archive,
            self.source,
            film="Gold",
            camera="F3",
            loaded_at="2025-06-02",
        )

    def test_crash_before_the_commit_leaves_no_roll(self):
        self.crash_at("shutil.copy2")

        self.assertEqual(rolls.list_all(self.conn), [])
        self.assertFalse((self.archive / "2025").exists())
        roll_id = self.import_again()
        self.assertEqual([roll.id for roll in rolls.list_all(self.conn)], [roll_id])
        self.assertEqual(rolls.get(self.conn, roll_id).scans_dir, "2025/06-02")
        self.assertIn("Temporary data of an interrupted operation", self.rl("doctor"))
        self.rl("doctor", "--fix")
        self.assertEqual(self.rl("doctor"), "OK\n")

    def test_crash_after_the_commit_is_finished_by_doctor(self):
        self.crash_at("roll.app.workspace.scans.os.rename")

        (roll,) = rolls.list_all(self.conn)
        self.assertEqual(roll.scans_dir, "2025/06-02")
        self.assertEqual(list((self.archive / "2025/06-02").iterdir()), [])
        self.assertIn("Unfinished folder move", self.rl("doctor", code=1))
        self.rl("doctor", "--fix")

        self.assertEqual([r.id for r in rolls.list_all(self.conn)], [roll.id])
        self.assertTrue((self.archive / "2025/06-02/01.jpg").is_file())
        self.assertEqual(self.conn.execute("SELECT * FROM fs_moves").fetchall(), [])
        self.assertEqual(list((self.archive / ".roll/tmp").iterdir()), [])
        self.assertEqual(self.rl("doctor"), "OK\n")
