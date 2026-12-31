import sqlite3
import tempfile
import unittest
from pathlib import Path

from roll.app.workspace import (
    archive_db,
    db,
    dictionaries,
    equipment,
    rolls,
)
from fastapi.testclient import TestClient

from roll.app.archive.search import search_rolls_by_filters
from roll.app.archive.selection import select_rolls
from roll.app.archive.stats import build_stats_report
from roll.web.server import create_app
from tests.support import ArchiveCase

ROLL = "6f1c1f4e-2d4b-4f5e-9a51-2b3c4d5e6f70"


def version_2_archive(root: Path) -> Path:
    """An archive as the previous release left it: schema 2 with a camera and a roll."""
    archive = root / "archive"
    (archive / ".roll").mkdir(parents=True)
    conn = sqlite3.connect(db.db_path(archive))
    for version, sql in db.migrations()[:2]:
        conn.executescript(sql + f"\nPRAGMA user_version = {version};")
    conn.executescript(
        f"""
        INSERT INTO films (id, name, key) VALUES (1, 'Portra', 'portra');
        INSERT INTO cameras (id, name, key) VALUES (1, 'Pentax KM', 'pentax km');
        INSERT INTO rolls (id, status, film_id, camera_id, loaded_at, created_at,
                           updated_at)
        VALUES ('{ROLL}', 'processed', 1, 1, '2025-06-02', 't', 't');
        """
    )
    conn.commit()
    conn.close()
    return archive


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = version_2_archive(Path(tmp.name))

    def test_upgrade_adds_equipment_and_guesses_nothing(self):
        conn = db.connect(self.archive)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], db.LATEST)
        self.assertEqual(
            equipment.cameras(conn),
            [dict(name="Pentax KM", interchangeable=None, mount=None)],
        )
        roll = rolls.get(conn, ROLL)
        self.assertEqual(
            (roll.camera, roll.lenses, roll.updated_at), ("Pentax KM", [], "t")
        )
        (copy,) = (self.archive / ".roll" / "backups").iterdir()
        self.assertRegex(copy.name, r"-v2\.db$")

    def test_a_failed_migration_leaves_version_2(self):
        with sqlite3.connect(db.db_path(self.archive)) as conn:
            conn.execute("CREATE TABLE lenses (id INTEGER)")  # 0003 cannot apply
        with self.assertRaises(sqlite3.OperationalError):
            db.connect(self.archive)
        with sqlite3.connect(db.db_path(self.archive)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
            self.assertNotIn("mounts", tables)


class LensTests(ArchiveCase):
    def test_focal_and_aperture_are_normalized_lightly(self):
        for typed, expected in [
            ("50", "50mm"),
            ("50 mm", "50mm"),
            ("28 - 70", "28-70mm"),
            ("about 50", "about 50"),
            ("", None),
        ]:
            with self.subTest(focal=typed):
                self.assertEqual(equipment.focal(typed), expected)
        for typed, expected in [
            ("1.4", "f/1.4"),
            ("f1.4", "f/1.4"),
            ("F/2", "f/2"),
            ("1:2.8", "1:2.8"),
        ]:
            with self.subTest(aperture=typed):
                self.assertEqual(equipment.aperture(typed), expected)

    def test_a_label_names_one_lens(self):
        lens = equipment.ensure_lens(self.conn, "Helios-44-2", "58", "2", "M42")
        for text in ("Helios-44-2 · 58mm · f/2", "helios-44-2 · 58 mm · F2"):
            with self.subTest(text=text):
                self.assertEqual(equipment.resolve_lens(self.conn, text), lens)
        other = equipment.resolve_lens(self.conn, "Helios-44-2")
        self.assertNotEqual(other, lens)  # no focal length: another lens
        self.assertEqual(
            [item["label"] for item in equipment.lenses(self.conn)],
            ["Helios-44-2", "Helios-44-2 · 58mm · f/2"],
        )
        with self.assertRaises(ValueError):
            equipment.ensure_lens(self.conn, "Helios · 44")

    def test_fits_directly_or_through_an_adapter(self):
        equipment.set_camera(self.conn, "FM2", interchangeable=True, mount="Nikon F")
        equipment.set_camera(self.conn, "EOS 5", interchangeable=True, mount="EF")
        equipment.ensure_lens(self.conn, "Nikkor", "50", "1.4", "Nikon F")
        equipment.ensure_lens(self.conn, "Takumar", "55", "1.8", "M42")
        equipment.ensure_lens(self.conn, "Mystery")
        equipment.ensure_adapter(self.conn, "M42", "Nikon F")
        equipment.ensure_adapter(self.conn, "M42", "EF")
        equipment.ensure_adapter(self.conn, "Nikon F", "EF")
        self.assertEqual(
            equipment.fits(self.conn, "FM2"),
            {"Nikkor · 50mm · f/1.4": None, "Takumar · 55mm · f/1.8": "M42 → Nikon F"},
        )
        self.assertEqual(
            equipment.fits(self.conn, "EOS 5"),
            {
                "Nikkor · 50mm · f/1.4": "Nikon F → EF",
                "Takumar · 55mm · f/1.8": "M42 → EF",
            },
        )
        with self.assertRaises(ValueError):
            equipment.ensure_adapter(self.conn, "M42", "m42")

    def test_free_text_lenses_go_on_rolls_and_through_an_export(self):
        for focal, aperture in (("28-70", "3.5-4.5"), ("50", "1,4")):
            equipment.ensure_lens(self.conn, "Zoom", focal, aperture)
        labels = [lens["label"] for lens in equipment.lenses(self.conn)]
        self.assertEqual(labels, ["Zoom · 28-70mm · 3.5-4.5", "Zoom · 50mm · 1,4"])
        roll = rolls.create(
            self.conn, film="Portra", camera="F3", loaded_at="2025-06-02", lenses=labels
        )
        self.assertEqual(roll.lenses, labels)
        target = self.root / "restored"
        archive_db.create_archive(target)
        archive_db.import_archive(target, archive_db.export_archive(self.archive))
        restored = db.connect(target)
        self.addCleanup(restored.close)
        self.assertEqual(rolls.list_all(restored)[0].lenses, labels)

    def test_merging_mounts_never_joins_an_adapter_to_itself(self):
        equipment.ensure_adapter(self.conn, "M42", "Nikon F")
        with self.assertRaisesRegex(ValueError, "adapter"):
            dictionaries.merge(self.conn, "mounts", "M42", "Nikon F")
        self.assertEqual(dictionaries.values(self.conn, "mounts"), ["M42", "Nikon F"])
        self.assertEqual(equipment.adapters(self.conn)[0]["lens_mount"], "M42")

    def test_a_roll_takes_any_lens_and_keeps_it_with_another_camera(self):
        equipment.set_camera(self.conn, "Olympus mju", interchangeable=False)
        roll = rolls.create(
            self.conn,
            film="Portra",
            camera="Olympus mju",
            loaded_at="2025-06-02",
            lenses=["Takumar · 55mm"],
        )
        self.assertEqual(roll.lenses, ["Takumar · 55mm"])
        roll = rolls.set_lenses(self.conn, roll.id, ["Jupiter-9", "takumar · 55 MM"])
        self.assertEqual(roll.lenses, ["Jupiter-9", "Takumar · 55mm"])
        roll = rolls.update(self.conn, roll.id, camera="FM2")
        self.assertEqual(roll.lenses, ["Jupiter-9", "Takumar · 55mm"])
        self.assertEqual(rolls.set_lenses(self.conn, roll.id, []).lenses, [])


class LensSearchTests(ArchiveCase):
    def setUp(self):
        super().setUp()
        for day, lenses in (("01", ["Helios-44-2 · 58mm · f/2"]), ("02", [])):
            rolls.create(
                self.conn,
                film="Portra",
                camera="FM2",
                loaded_at=f"2025-06-{day}",
                lenses=lenses,
            )

    def test_filter_by_label_or_name(self):
        for wanted in (
            "Helios-44-2 · 58mm · f/2",
            "helios-44-2 · 58 mm · F2",
            "Helios-44-2",
        ):
            with self.subTest(wanted=wanted):
                found = select_rolls([self.archive], lenses=[wanted])
                self.assertEqual([r.loaded_at for _, r in found], ["2025-06-01"])
        self.assertEqual(select_rolls([self.archive], lenses=["Helios"]), [])

    def test_search_and_stats_count_lenses(self):
        found = search_rolls_by_filters([self.archive], query="58mm")
        self.assertEqual([r.loaded_at for _, r in found], ["2025-06-01"])
        report = build_stats_report(self.archive)
        self.assertEqual(dict(report.lens_counts), {"Helios-44-2 · 58mm · f/2": 1})


class TransferTests(ArchiveCase):
    def restore(self, exported):
        target = self.root / "restored"
        archive_db.create_archive(target)
        archive_db.import_archive(target, exported)
        conn = db.connect(target)
        self.addCleanup(conn.close)
        return conn

    def test_export_and_import_keep_equipment(self):
        equipment.set_camera(self.conn, "FM2", interchangeable=True, mount="Nikon F")
        dictionaries.ensure(self.conn, "cameras", "Zenit")
        equipment.ensure_lens(
            self.conn, "Helios", mount=equipment.camera_mount(self.conn, "Zenit")
        )
        equipment.set_camera(self.conn, "Olympus mju", interchangeable=False)
        dictionaries.ensure(self.conn, "cameras", "Pentax KM")  # not set
        dictionaries.ensure(self.conn, "mounts", "Leica M")  # used by nothing
        equipment.ensure_lens(self.conn, "Nikkor", "50", "1.4", "Nikon F")
        equipment.ensure_lens(self.conn, "Unused")
        equipment.ensure_adapter(self.conn, "M42", "Nikon F", "Fotodiox")
        rolls.create(
            self.conn,
            film="Portra",
            camera="FM2",
            loaded_at="2025-06-02",
            lenses=["Nikkor · 50mm · f/1.4"],
        )
        conn = self.restore(archive_db.export_archive(self.archive))
        for read in (
            equipment.cameras,
            equipment.lenses,
            equipment.adapters,
            lambda c: dictionaries.values(c, "mounts"),
            lambda c: [r.lenses for r in rolls.list_all(c)],
        ):
            with self.subTest(read=read):
                self.assertEqual(read(conn), read(self.conn))

    def test_a_format_1_export_still_imports(self):
        rolls.create(self.conn, film="Portra", camera="F3", loaded_at="2025-06-02")
        exported = archive_db.export_archive(self.archive)
        (exported / "equipment.toml").unlink()
        manifest = (exported / "manifest.toml").read_text()
        manifest = manifest.replace("format = 2", "format = 1")
        manifest = "\n".join(
            line for line in manifest.splitlines() if "equipment." not in line
        )
        (exported / "manifest.toml").write_text(manifest)
        for roll in (exported / "rolls").iterdir():
            text = roll.read_text().replace("lenses = []\n", "")
            roll.write_text(text)
        conn = self.restore(exported)
        self.assertEqual([r.camera for r in rolls.list_all(conn)], ["F3"])
        self.assertEqual(equipment.cameras(conn)[0]["interchangeable"], None)

    def test_equipment_alone_makes_an_archive_not_empty(self):
        exported = archive_db.export_archive(self.archive)
        equipment.ensure_lens(self.conn, "Nikkor")
        with self.assertRaises(ValueError):
            archive_db.import_archive(self.archive, exported)

    def test_an_invalid_field_is_refused(self):
        equipment.ensure_lens(self.conn, "Nikkor", mount="Nikon F")
        exported = archive_db.export_archive(self.archive)
        path = exported / "equipment.toml"
        path.write_text(path.read_text().replace('mount = "Nikon F"', "mount = 7"))
        with self.assertRaisesRegex(ValueError, "mount"):
            archive_db.import_archive(self.root, exported)

    def test_equipment_that_does_not_survive_fails_the_check(self):
        equipment.ensure_adapter(self.conn, "M42", "Nikon F", "Adapter")
        exported = archive_db.export_archive(self.archive)
        path = exported / "equipment.toml"
        # A second adapter with the same name would be taken for the first one.
        path.write_text(
            path.read_text()
            + '\n[[adapters]]\nname = "adapter"\nlens_mount = "M42"\ncamera_mount = "EF"\n'
        )
        manifest = exported / "manifest.toml"
        manifest.write_text(
            manifest.read_text().replace(
                '"equipment.adapters" = 1', '"equipment.adapters" = 2'
            )
        )
        with self.assertRaisesRegex(ValueError, "equipment.toml"):
            self.restore(exported)


class EquipmentWebTests(ArchiveCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(
            create_app(self.archive, 8000), base_url="http://127.0.0.1:8000"
        )
        self.addCleanup(self.client.close)

    def post(self, path, **data):
        response = self.client.post(
            "/api/" + path,
            json=data,
            headers={"Origin": "http://127.0.0.1:8000", "X-Roll": "1"},
        )
        return response.status_code, response.json()

    def test_forms_add_and_edit_equipment(self):
        self.post("cameras", name="Olympus mju", interchangeable=False, mount="X")
        self.post("cameras", name="FM2", interchangeable=True, mount="Nikon F")
        self.post("cameras", name="Pentax KM")  # the Load form: lens type not set
        self.post("lenses", name="Takumar", focal="55", aperture="1.8")
        self.post("lenses/mount", lens="Takumar · 55mm · f/1.8", mount="M42")
        status, shelf = self.post("adapters", lens_mount="M42", camera_mount="Nikon F")
        self.assertEqual(status, 200)
        gear = shelf["equipment"]
        self.assertEqual(
            [(c["name"], c["interchangeable"], c["mount"]) for c in gear["cameras"]],
            [
                ("FM2", True, "Nikon F"),
                ("Olympus mju", False, None),
                ("Pentax KM", None, None),
            ],
        )
        self.assertEqual(
            gear["lenses"][0]["fits"], [dict(camera="FM2", via="M42 → Nikon F")]
        )
        self.assertEqual(gear["adapters"][0]["name"], "M42 → Nikon F")
        self.assertEqual(gear["mounts"], ["M42", "Nikon F"])

        self.post("cameras", name="FM2")  # naming a camera again keeps its lens type
        shelf = self.client.get("/api/stock").json()
        self.assertTrue(shelf["equipment"]["cameras"][0]["interchangeable"])

    def test_adding_an_existing_camera_changes_nothing(self):
        self.post("cameras", name="FM2", interchangeable=True, mount="Nikon F")
        status, _ = self.post("cameras", name="fm2", interchangeable=False, new=True)
        self.assertEqual(status, 400)
        camera = self.client.get("/api/stock").json()["equipment"]["cameras"][0]
        self.assertEqual(
            (camera["interchangeable"], camera["mount"]), (True, "Nikon F")
        )

    def gear(self):
        return self.client.get("/api/stock").json()["equipment"]

    def test_linking_by_camera_needs_no_mount_name(self):
        self.post("cameras", name="Nikon FM2")  # lens type not set
        self.post("lenses", name="Nikkor", focal="50", with_camera="Nikon FM2")
        self.post("cameras", name="Nikon F3", with_camera="nikon fm2", new=True)
        gear = self.gear()
        self.assertEqual(
            [(c["name"], c["interchangeable"], c["mount"]) for c in gear["cameras"]],
            [
                ("Nikon F3", True, "Nikon FM2 mount"),
                ("Nikon FM2", True, "Nikon FM2 mount"),
            ],
        )
        self.assertEqual(
            [f["camera"] for f in gear["lenses"][0]["fits"]], ["Nikon F3", "Nikon FM2"]
        )

    def test_a_known_mount_wins_over_a_new_one(self):
        self.post("cameras", name="FM2", interchangeable=True, mount="Nikon F")
        self.post("cameras", name="Pentax KM")
        self.post("lenses", name="Takumar", mount="M42")
        self.post("lenses", name="Nikkor", with_camera="FM2")  # the camera has one
        self.post(
            "lenses/mount", lens="Takumar", with_camera="Pentax KM"
        )  # the lens has one
        self.post("cameras", name="F3", with_camera="FM2", new=True)
        mounts = {c["name"]: c["mount"] for c in self.gear()["cameras"]}
        self.assertEqual(
            mounts, {"F3": "Nikon F", "FM2": "Nikon F", "Pentax KM": "M42"}
        )
        lenses = {lens["name"]: lens["mount"] for lens in self.gear()["lenses"]}
        self.assertEqual(lenses, {"Nikkor": "Nikon F", "Takumar": "M42"})

    def test_sharing_lenses_keeps_a_mount_either_side_has(self):
        self.post("cameras", name="FM2", interchangeable=True, mount="Nikon F")
        self.post("cameras", name="F3")
        self.post("cameras", name="FM2", interchangeable=True, with_camera="F3")
        self.post(
            "cameras", name="Olympus mju", interchangeable=False, with_camera="F3"
        )
        self.assertEqual(
            [
                (c["name"], c["interchangeable"], c["mount"])
                for c in self.gear()["cameras"]
            ],
            [
                ("F3", True, "Nikon F"),
                ("FM2", True, "Nikon F"),
                ("Olympus mju", False, None),
            ],
        )

    def test_a_refused_link_changes_nothing(self):
        self.post("cameras", name="Olympus mju", interchangeable=False)
        self.post("cameras", name="FM2")
        self.post("lenses", name="Nikkor")
        for path, data in [
            ("lenses", dict(name="Zuiko", with_camera="Olympus mju")),
            ("lenses", dict(name="nikkor", with_camera="FM2")),  # a duplicate
            ("cameras", dict(name="FM2", with_camera="FM2")),
            ("lenses/mount", dict(lens="Nikkor", with_camera="Missing")),
        ]:
            with self.subTest(path=path, data=data):
                self.assertEqual(self.post(path, **data)[0], 400)
        gear = self.gear()
        self.assertEqual(gear["mounts"], [])
        self.assertEqual(
            [(c["name"], c["interchangeable"]) for c in gear["cameras"]],
            [("FM2", None), ("Olympus mju", False)],
        )

    def test_invalid_equipment_is_refused(self):
        self.post("lenses", name="Jupiter-9")
        self.post("adapters", lens_mount="M42", camera_mount="EF")
        for path, data in [
            ("lenses", dict(name="jupiter-9", mount="M39")),
            ("adapters", dict(lens_mount="m42", camera_mount="ef")),
            ("adapters", dict(lens_mount="M42", camera_mount="m42")),
            ("lenses", dict(name="Helios · 44")),
            ("lenses/mount", dict(lens="Missing", mount="M42")),
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.post(path, **data)[0], 400)

    def test_unused_equipment_is_deleted_with_its_own_mounts(self):
        self.post("cameras", name="FM2", interchangeable=True, mount="Nikon F")
        self.post("cameras", name="Typo", interchangeable=True, mount="Typo mount")
        self.post("lenses", name="Zoom", focal="35-70", aperture="3.5-4.5", mount="M42")
        self.post("adapters", lens_mount="M42", camera_mount="Nikon F")
        lens = self.gear()["lenses"][0]["label"]
        for kind, name, mounts in [
            ("cameras", "Typo", ["M42", "Nikon F"]),
            ("lenses", lens, ["M42", "Nikon F"]),  # the adapter still has M42
            ("adapters", "M42 → Nikon F", ["Nikon F"]),  # FM2 still has Nikon F
        ]:
            with self.subTest(kind=kind):
                status, shelf = self.post("equipment/delete", kind=kind, name=name)
                self.assertEqual(status, 200)
                self.assertEqual(shelf["equipment"]["mounts"], mounts)
        gear = self.gear()
        self.assertEqual([c["name"] for c in gear["cameras"]], ["FM2"])
        self.assertEqual((gear["lenses"], gear["adapters"]), ([], []))

    def test_used_or_unknown_equipment_is_not_deleted(self):
        self.post(
            "rolls",
            film="Portra",
            film_iso=400,
            film_format="35mm",
            camera="FM2",
            loaded_at="2025-06-02",
            lenses=["Nikkor · 50mm"],
        )
        before = self.gear()
        for kind, name in [
            ("cameras", "FM2"),
            ("lenses", "Nikkor · 50mm"),
            ("cameras", "Missing"),
            ("lenses", "Missing"),
            ("adapters", "Missing"),
        ]:
            with self.subTest(kind=kind, name=name):
                status, body = self.post("equipment/delete", kind=kind, name=name)
                self.assertEqual(status, 400)
                self.assertIn(name, body["detail"])  # not a raw database error
        self.assertEqual(self.gear(), before)

    def test_roll_forms_save_lenses(self):
        _, shelf = self.post(
            "stock", film="Portra", film_iso=400, film_format="35mm", quantity=1
        )
        item = shelf["stock"][0]["id"]
        status, roll = self.post(
            f"stock/{item}/load",
            camera="FM2",
            loaded_at="2025-06-02",
            lenses=["Nikkor · 50mm"],
        )
        self.assertEqual((status, roll["lenses"]), (200, ["Nikkor · 50mm"]))
        _, roll = self.post(f"rolls/{roll['id']}", lenses=["Jupiter-9"], name="Trip")
        self.assertEqual((roll["name"], roll["lenses"]), ("Trip", ["Jupiter-9"]))
        _, roll = self.post(f"rolls/{roll['id']}", comment="no lens change")
        self.assertEqual(roll["lenses"], ["Jupiter-9"])
        _, roll = self.post(
            "rolls",
            film="Portra · ISO 400 · 35mm",
            camera="Olympus mju",
            loaded_at="2025-06-03",
            lenses=[],
        )
        self.assertEqual(roll["lenses"], [])

    def test_rolls_show_their_lenses(self):
        roll = rolls.create(
            self.conn,
            film="Portra",
            camera="FM2",
            loaded_at="2025-06-02",
            lenses=["Nikkor · 50mm"],
        )
        found = {r["id"]: r for r in self.client.get("/api/rolls").json()["rolls"]}
        self.assertEqual(found[roll.id]["lenses"], ["Nikkor · 50mm"])


if __name__ == "__main__":
    unittest.main()
