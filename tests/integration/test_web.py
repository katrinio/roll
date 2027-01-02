import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from roll.app.workspace import archive_db, db, rolls, scans, stock
from roll.app.workspace.lock import archive_lock
from roll.web.server import create_app
from tests.support import scan
from tests.unit.test_archive_db import legacy_archive

URL = "http://127.0.0.1:8769"


class WebCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.make_archive()
        self.source = self.base / "scans"
        self.source.mkdir()
        self.scan = self.source / "1.JPEG"
        Image.new("RGB", (40, 60), "red").save(self.scan)
        self.client = TestClient(create_app(self.root, 8769), base_url=URL)
        self.addCleanup(self.client.close)
        self.conn = db.connect(self.root)
        self.addCleanup(self.conn.close)

    def make_archive(self):
        root = self.base / "archive"
        root.mkdir()
        archive_db.create_archive(root)
        return root

    def post(self, path, /, **data):
        return self.client.post(
            "/api/" + path, json=data, headers={"Origin": URL, "X-Roll": "1"}
        )

    def preview(self):
        return self.post("preview", path=str(self.source))

    def confirm(self, ticket):
        return self.post(
            "import",
            ticket=ticket,
            name='Kyoto "25"',
            loaded_at="2025-06-02",
            film="Gold",
            film_iso=200,
            film_format="35mm",
            camera="F3",
            tags="city, CITY",
        )

    def listed(self):
        return self.client.get("/api/rolls").json()["rolls"]

    def year_folders(self):
        return [p.name for p in self.root.iterdir() if p.name != ".roll"]


class WebTests(WebCase):
    def test_a_missing_database_is_named_on_your_own_computer(self):
        path = db.db_path(self.root)
        path.rename(path.with_suffix(".moved"))
        answer = self.client.get("/api/rolls")
        self.assertEqual(answer.status_code, 400)
        self.assertIn(str(path), answer.json()["detail"])

    def test_local_only_and_static(self):
        self.assertIn("Search archive", self.client.get("/").text)
        self.assertEqual(self.listed(), [])
        self.assertEqual(
            self.client.get("/api/rolls", headers={"Host": "evil.test"}).status_code,
            403,
        )
        for origin in [URL, "https://evil.test"]:
            self.assertEqual(
                self.client.post("/api/pick", headers={"Origin": origin}).status_code,
                403,
            )
        self.assertEqual(
            self.client.post(
                "/api/pick", headers={"Origin": "https://evil.test", "X-Roll": "1"}
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/sheet/arbitrary").status_code, 404)
        self.assertEqual(self.post("tags/arbitrary", value="x").status_code, 404)
        with patch("roll.web.server.pick_folder", return_value=str(self.source)):
            self.assertEqual(self.post("pick").json(), str(self.source))

    def test_preview_import_and_tags(self):
        original = self.scan.read_bytes()
        text = 'film="HP5" # not read any more\nkeywords=["OLD"]\n'
        (self.source / "roll.toml").write_text(text)
        preview = self.preview().json()
        self.assertTrue(preview["image"])
        self.assertEqual(preview["name"], "scans")
        self.assertEqual(self.year_folders(), [])
        result = self.confirm(preview["ticket"])
        self.assertEqual(result.status_code, 200, result.text)
        roll = result.json()
        self.assertEqual(rolls.get(self.conn, roll["id"]).id, roll["id"])  # a UUID
        self.assertEqual(roll["film"], "Gold · ISO 200 · 35mm")
        self.assertEqual(roll["keywords"], ["CITY"])
        self.assertEqual(self.confirm(preview["ticket"]).status_code, 400)
        self.assertEqual(self.preview().status_code, 400)  # same scans already linked
        folder = self.root / "2025/06-02"
        self.assertEqual(rolls.get(self.conn, roll["id"]).scans_dir, "2025/06-02")
        self.assertEqual(original, (folder / self.scan.name).read_bytes())
        self.assertEqual(original, self.scan.read_bytes())
        self.assertEqual(text, (self.source / "roll.toml").read_text())
        self.assertFalse((folder / "roll.toml").exists())
        self.assertEqual(
            self.client.get("/api/sheet/" + roll["id"]).content,
            (folder / "contact-sheet.jpg").read_bytes(),
        )
        path = "tags/" + roll["id"]
        self.assertEqual(
            self.post(path, value="night").json()["keywords"], ["CITY", "NIGHT"]
        )
        self.assertEqual(rolls.get(self.conn, roll["id"]).keywords, ["CITY", "NIGHT"])
        self.assertEqual(self.post(path, value="NIGHT", remove=True).status_code, 200)
        self.assertEqual(rolls.get(self.conn, roll["id"]).keywords, ["CITY"])
        self.assertEqual(self.post(path, value=" ").status_code, 400)
        self.assertEqual(self.listed()[0]["name"], 'Kyoto "25"')

    def test_permissions_stay_readable(self):
        self.confirm(self.preview().json()["ticket"])
        folder = self.root / "2025/06-02"
        self.assertEqual(
            folder.stat().st_mode & 0o777, self.root.stat().st_mode & 0o777
        )

    def test_scans_are_counted_without_changing_anything(self):
        scan(self.source / "2.png")
        (self.source / "notes.txt").write_text("f/8")
        before = list(self.conn.iterdump())
        counted = self.post("scans", path=f" {self.source} ")
        self.assertEqual(counted.json(), {"count": 2, "folder": "scans"})
        self.assertEqual(self.post("scans", path=str(self.base)).status_code, 400)
        self.assertEqual(list(self.conn.iterdump()), before)
        self.assertEqual(self.year_folders(), [])

    def test_invalid_or_changed_source(self):
        self.assertEqual(self.post("preview", path="relative").status_code, 400)
        ticket = self.preview().json()["ticket"]
        self.scan.write_bytes(b"bad")
        self.assertEqual(self.confirm(ticket).status_code, 400)
        self.assertEqual(self.preview().status_code, 400)
        self.scan.unlink()
        self.assertEqual(self.preview().status_code, 400)
        self.assertEqual(self.year_folders(), [])
        self.assertEqual(self.listed(), [])

    def test_in_place_and_symlinks(self):
        folder = self.root / "2025/trip"
        folder.parent.mkdir()
        self.source.rename(folder)
        self.source = folder
        preview = self.preview().json()
        self.assertTrue(preview["in_place"])
        roll = self.confirm(preview["ticket"]).json()
        self.assertEqual(rolls.get(self.conn, roll["id"]).scans_dir, "2025/trip")
        self.assertEqual(self.preview().status_code, 400)
        sheet = folder / "contact-sheet.jpg"
        sheet.unlink()
        self.assertFalse(self.listed()[0]["sheet"])
        sheet.symlink_to(folder / "1.JPEG")
        self.assertEqual(self.client.get("/api/sheet/" + roll["id"]).status_code, 404)

    def test_no_partial_import_on_copy_error(self):
        ticket = self.preview().json()["ticket"]
        with patch("shutil.copy2", side_effect=OSError("disk full")):
            self.assertEqual(self.confirm(ticket).status_code, 400)
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.year_folders(), [])
        self.assertEqual(list((self.root / ".roll/tmp").iterdir()), [])
        self.assertTrue(self.scan.exists())

    def test_busy_archive_is_a_conflict(self):
        ticket = self.preview().json()["ticket"]
        held, release = threading.Event(), threading.Event()

        def hold():
            with archive_lock(self.root):
                held.set()
                release.wait()

        thread = threading.Thread(target=hold)
        thread.start()
        held.wait()
        try:
            with patch("roll.app.workspace.scans.archive_lock") as lock:
                lock.side_effect = lambda archive: archive_lock(archive, timeout=0.1)
                self.assertEqual(self.confirm(ticket).status_code, 409)
        finally:
            release.set()
            thread.join()
        self.assertEqual(self.listed(), [])

    def test_cli_changes_show_up_in_web(self):
        roll = rolls.create(
            self.conn, film="HP5", camera="M6", loaded_at="2024-12-24", name="Winter"
        )
        listed = self.listed()
        self.assertEqual(
            (listed[0]["id"], listed[0]["name"], listed[0]["sheet"]),
            (roll.id, "Winter", False),
        )
        rolls.update(self.conn, roll.id, camera="Leica M6")
        rolls.finish(self.conn, roll.id)
        rolls.add_terms(self.conn, roll.id, "keywords", ["snow"])
        scans.ensure_folder(self.conn, self.root, roll.id)
        scan(self.root / "2024/12-24/01.jpg")
        (self.root / "2024/12-24/contact-sheet.jpg").write_bytes(b"jpeg")
        shown = self.listed()[0]
        self.assertEqual(
            (shown["camera"], shown["status"], shown["keywords"], shown["sheet"]),
            ("Leica M6", "archived", ["SNOW"], True),
        )
        self.assertEqual(self.client.get("/api/sheet/" + roll.id).content, b"jpeg")


class LifecycleWebTests(WebCase):
    def shelf(self):
        return self.client.get("/api/stock").json()["stock"]

    def color(self):
        stock.add(self.conn, "Color 92", 2)
        return stock.add(self.conn, "Color 92", 1, "Expired 2022")

    def test_edit_stock_film_only_or_everywhere(self):
        item = self.color()
        roll = rolls.create(
            self.conn,
            camera="F3",
            film=item.film,
            loaded_at="2025-06-02",
            status="archived",
        )
        data = dict(
            film="Color",
            film_iso=100,
            film_format="35mm",
            previous=item.film,
            stock_id=item.id,
            expected=1,
        )
        self.assertEqual(
            self.post("films/edit", **data, everywhere=[1, 1]).status_code, 409
        )
        self.assertEqual(self.post("films/edit", **data).status_code, 200)
        self.assertEqual(rolls.get(self.conn, roll.id).film, item.film)
        self.assertEqual(
            [(i.film, i.quantity) for i in stock.items(self.conn)],
            [("Color · ISO 100 · 35mm", 1), ("Color 92", 2)],
        )
        self.assertEqual(
            self.post("films/edit", **data, everywhere=[1, 1]).status_code, 409
        )
        # The corrected film is saved by now: joining it is confirmed by its label.
        data |= dict(stock_id=None, roll_id=roll.id, expected=None, everywhere=[1, 1])
        self.assertEqual(self.post("films/edit", **data).status_code, 409)
        self.assertEqual(rolls.get(self.conn, roll.id).film, item.film)
        data["merge"] = "Color · ISO 100 · 35mm"
        self.assertEqual(self.post("films/edit", **data).status_code, 200)
        self.assertEqual(rolls.get(self.conn, roll.id).film, "Color · ISO 100 · 35mm")
        self.assertEqual(sum(i.quantity for i in stock.items(self.conn)), 3)
        self.assertEqual(
            {i.film for i in stock.items(self.conn)}, {"Color · ISO 100 · 35mm"}
        )

    def test_correcting_a_legacy_name_preserves_missing_details_and_the_failure_reason(
        self,
    ):
        item = stock.add(self.conn, "Gld", 2, failed=True, failed_comment="Dropped")
        data = dict(
            stock_id=item.id, previous=item.film, expected=2, quantity=3, comment="Box"
        )
        self.assertEqual(
            self.post("films/edit", **data, film="Gold", film_iso=-1).status_code, 400
        )
        self.assertEqual(stock.get(self.conn, item.id), item)
        self.assertEqual(self.post("films/edit", **data, film="Gold").status_code, 200)
        (changed,) = stock.items(self.conn)
        self.assertEqual(
            (changed.film, changed.quantity, changed.comment, changed.failed_comment),
            ("Gold", 3, "Box", "Dropped"),
        )

    def test_delete_one_or_all_checks_the_quantity(self):
        item = stock.add(self.conn, "Gold", 3, failed=True, failed_comment="Dropped")
        path = f"stock/{item.id}/delete"
        self.assertEqual(self.post(path, expected=3, quantity=1).status_code, 200)
        self.assertEqual(self.post(path, expected=3, quantity=3).status_code, 409)
        self.assertEqual(stock.get(self.conn, item.id).quantity, 2)
        self.assertEqual(self.post(path, expected=2, quantity=2).status_code, 200)
        self.assertEqual(self.shelf(), [])

    def test_delete_roll_keeps_local_scans_and_sheet(self):
        folder = self.root / "2025/trip"
        scan(folder / "1.jpg")
        scan(folder / "contact-sheet.jpg")
        roll = rolls.create(
            self.conn,
            film="Gold",
            camera="F3",
            loaded_at="2025-06-02",
            scans_dir="2025/trip",
        )
        path = f"rolls/{roll.id}/delete"
        seen = self.listed()[0]
        rolls.update(self.conn, roll.id, comment="Changed")
        self.assertEqual(self.post(path, revision=seen["revision"]).status_code, 409)
        self.assertEqual(
            self.post(path, revision=self.listed()[0]["revision"]).status_code, 200
        )
        self.assertEqual(self.listed(), [])
        self.assertTrue((folder / "1.jpg").is_file())
        self.assertTrue((folder / "contact-sheet.jpg").is_file())

    def test_stale_load_takes_nothing_and_shows_the_shelf(self):
        item = stock.add(self.conn, "Color 92", 1)
        rolls.load_from_stock(self.conn, item.id, camera="LC-A", loaded_at="2025-06-01")
        stock.add(
            self.conn, "Purple", 1
        )  # another session, after the page showed Color 92

        answer = self.post(f"stock/{item.id}/load", camera="F3", loaded_at="2025-06-02")
        self.assertEqual(answer.status_code, 409, answer.text)
        self.assertIn("used up", answer.json()["detail"])
        self.assertEqual(
            [(i["film"], i["quantity"]) for i in self.shelf()], [("Purple", 1)]
        )
        self.assertEqual([r.camera for r in rolls.list_all(self.conn)], ["LC-A"])

    def test_add_camera(self):
        self.post("cameras", name="  Pentax KM ")
        self.assertEqual(
            self.post("cameras", name="pentax km").json()["cameras"], ["Pentax KM"]
        )
        self.assertEqual(self.post("cameras", name=" ").status_code, 400)
        roll = self.post(
            "rolls",
            film="HP5",
            film_iso=400,
            film_format="35mm",
            camera="pentax km",
            loaded_at="2025-06-02",
        )
        self.assertEqual(roll.json()["camera"], "Pentax KM")
        self.assertEqual(self.client.get("/api/stock").json()["cameras"], ["Pentax KM"])

    def test_shelf_positions_and_stale_edits(self):
        expired = self.color()
        self.post(
            "stock", film="color 92", quantity=1
        )  # restock merges into the plain one
        self.assertEqual(
            [(i["film"], i["quantity"], i["comment"]) for i in self.shelf()],
            [("Color 92", 3, None), ("Color 92", 1, "Expired 2022")],
        )
        plain = self.shelf()[0]["id"]
        stock.take(self.conn, plain)  # the CLI loads one while the page shows ×3

        stale = self.post(f"stock/{plain}", quantity=5, expected=3, comment="Box")
        self.assertEqual(stale.status_code, 409)
        self.assertIn("×2", stale.json()["detail"])
        self.assertIsNone(stock.get(self.conn, plain).comment)  # nothing half-saved
        self.post(f"stock/{plain}", restock=1)
        self.post(f"stock/{plain}", quantity=4, expected=3, comment="Box")
        self.assertEqual(
            (stock.get(self.conn, plain).quantity, stock.get(self.conn, plain).comment),
            (4, "Box"),
        )
        self.assertEqual(
            self.post(f"stock/{plain}", comment="Expired 2022").status_code, 400
        )
        self.assertEqual(
            self.post(f"stock/{expired.id}", quantity=0, expected=1).status_code, 400
        )
        self.assertEqual(self.post("stock/999", restock=1).status_code, 409)

    def test_load_and_manual_roll(self):
        expired = self.color()
        roll = self.post(
            f"stock/{expired.id}/load", camera="Pentax", loaded_at="2025-06-02"
        ).json()
        self.assertEqual(
            (roll["status"], roll["film"], roll["comment"]),
            ("loaded", "Color 92", "Expired 2022"),
        )
        self.assertEqual([i["quantity"] for i in self.shelf()], [2])
        plain = self.shelf()[0]["id"]
        roll = self.post(
            f"stock/{plain}/load",
            camera="Pentax",
            loaded_at="2025-06-03",
            keep_comment=False,
        ).json()
        self.assertEqual(roll["comment"], "")
        bad = self.post(f"stock/{plain}/load", camera="Pentax", loaded_at="June")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual([i["quantity"] for i in self.shelf()], [1])

        manual = self.post(
            "rolls",
            film="HP5",
            film_iso=400,
            film_format="35mm",
            camera="M6",
            loaded_at="2024-12-24",
        )
        self.assertEqual(manual.json()["status"], "loaded")
        self.assertEqual([i["quantity"] for i in self.shelf()], [1])
        self.assertEqual(
            self.post(
                "rolls", film="", camera="M6", loaded_at="2024-12-24"
            ).status_code,
            400,
        )
        films = self.client.get("/api/stock").json()["films"]
        self.assertIn("HP5 · ISO 400 · 35mm", [film["label"] for film in films])

    def test_edit_status_scans_and_sheet(self):
        roll = self.post(
            "rolls",
            film="Gold",
            film_iso=200,
            film_format="35mm",
            camera="F3",
            loaded_at="2025-06-02",
        ).json()
        self.assertEqual((roll["scans"], roll["sheet"]), (False, False))
        path = "rolls/" + roll["id"]
        edited = self.post(
            path,
            name="Kyoto",
            comment="Rainy",
            keywords=["city", "night"],
            features=["push +1"],
        ).json()
        self.assertEqual(
            (edited["name"], edited["comment"], edited["keywords"], edited["features"]),
            ("Kyoto", "Rainy", ["CITY", "NIGHT"], ["push +1"]),
        )
        dropped = self.post(path, keywords=["night"], keywords_seen=["CITY", "NIGHT"])
        self.assertEqual(dropped.json()["keywords"], ["NIGHT"])
        self.post(
            "tags/" + roll["id"], value="snow"
        )  # added after the form showed NIGHT
        stale = self.post(path, keywords=["night", "beach"], keywords_seen=["NIGHT"])
        self.assertEqual(stale.json()["keywords"], ["BEACH", "NIGHT", "SNOW"])
        # The form showed BEACH and NIGHT; meanwhile NIGHT is removed and CITY added.
        self.post("tags/" + roll["id"], value="night", remove=True)
        self.post("tags/" + roll["id"], value="city")
        diff = self.post(
            path,
            keywords=["beach", "night", "dune"],
            keywords_seen=["BEACH", "NIGHT"],
            features=["push +1", "expired"],
            features_seen=["push +1"],
        ).json()
        self.assertEqual(diff["keywords"], ["BEACH", "CITY", "DUNE", "SNOW"])
        self.assertEqual(diff["features"], ["expired", "push +1"])
        self.assertEqual(self.post(path, status="processing").status_code, 422)
        self.assertEqual(self.post(path, loaded_at="tomorrow").status_code, 400)

        with_scans = self.post(path + "/scans", path=str(self.source)).json()
        self.assertEqual(
            (with_scans["scans"], with_scans["sheet"], with_scans["status"]),
            (True, True, "archived"),
        )
        folder = self.root / "2025/06-02"
        sheet = (folder / "contact-sheet.jpg").read_bytes()

        self.post(path, camera="Pentax")  # the title of the existing sheet follows
        self.assertNotEqual((folder / "contact-sheet.jpg").read_bytes(), sheet)
        sheet = (folder / "contact-sheet.jpg").read_bytes()
        self.post(path, comment="Sunny")
        self.assertEqual((folder / "contact-sheet.jpg").read_bytes(), sheet)

        back = self.post(
            path + "/status", status="processing", expected="archived"
        ).json()
        self.assertEqual(
            (back["status"], back["scans"], back["sheet"]), ("processing", True, True)
        )
        (folder / "contact-sheet.jpg").unlink()
        self.assertFalse(self.listed()[0]["sheet"])
        built = self.post(path + "/sheet").json()
        self.assertEqual((built["sheet"], built["status"]), (True, "archived"))
        self.assertEqual(rolls.get(self.conn, roll["id"]).scans_dir, "2025/06-02")

    def test_edit_saves_the_original_and_its_copy(self):
        roll = rolls.create(self.conn, film="Gold", camera="F3", loaded_at="2025-06-02")
        saved = dict(
            original_source="slide", digital_copy="photo", original_status="lost"
        )
        self.assertEqual(self.post(f"rolls/{roll.id}", **saved).status_code, 200)
        shown = self.listed()[0]
        self.assertEqual({name: shown[name] for name in saved}, saved)

    def test_an_edit_is_saved_completely_or_not_at_all(self):
        roll = rolls.create(
            self.conn,
            film="Gold",
            camera="F3",
            loaded_at="2025-06-02",
            keywords=["city"],
        )
        edit = dict(
            name="Trip",
            camera="New camera",
            lenses=["New lens"],
            keywords=["night"],
            keywords_seen=["CITY"],
            features=["push +1"],
        )
        path = f"rolls/{roll.id}"
        before = list(self.conn.iterdump())
        with self.subTest("a lens is refused after the fields are written"):
            refused = self.post(path, **{**edit, "lenses": ["New lens", " "]})
            self.assertEqual(refused.status_code, 400)
            self.assertEqual(refused.json()["reason"], "validation")
            self.assertEqual(list(self.conn.iterdump()), before)
        with self.subTest("the database fails on the last write"):
            self.conn.execute(
                "CREATE TRIGGER fail BEFORE INSERT ON roll_features "
                "BEGIN SELECT RAISE(ABORT, 'disk failed'); END"
            )
            failed = self.post(path, **edit)
            self.conn.execute("DROP TRIGGER fail")
            self.assertEqual(
                failed.json(), {"detail": "disk failed", "reason": "server"}
            )
            self.assertEqual(list(self.conn.iterdump()), before)
        self.assertEqual(self.post(path, **edit).status_code, 200)
        self.assertEqual(self.listed()[0]["features"], ["push +1"])


class MigratedWebTests(WebCase):
    def make_archive(self):
        root = legacy_archive(self.base)
        self.assertEqual(archive_db.migrate(root).status, "migrated")
        return root

    def test_migrated_rolls_tags_and_import(self):
        def legacy():
            paths = self.root.rglob("*")
            return {p: p.read_bytes() for p in paths if p.suffix in (".toml", ".txt")}

        old = legacy()
        listed = {roll["name"]: roll for roll in self.listed()}
        self.assertEqual(set(listed), {"Kyoto", "2024-12-24"})
        kyoto = listed["Kyoto"]
        self.assertEqual(
            (kyoto["loaded_at"], kyoto["keywords"]), ("2025-06-02", ["CITY", "NIGHT"])
        )
        self.assertEqual(
            self.post("tags/" + kyoto["id"], value="temple").status_code, 200
        )
        self.assertIn("TEMPLE", rolls.get(self.conn, kyoto["id"]).keywords)

        roll = self.confirm(self.preview().json()["ticket"]).json()
        self.assertEqual(rolls.get(self.conn, roll["id"]).scans_dir, "2025/06-02-2")
        self.assertTrue(roll["sheet"])
        self.assertEqual(len(self.listed()), 3)
        self.assertEqual(old, legacy())
