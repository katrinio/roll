import base64
import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from roll.app.workspace import (
    accounts,
    archive_db,
    db,
    dictionaries,
    rolls,
    server_catalog,
    stock,
)
from roll.app.workspace.db import transaction
from roll.filesystem import SHEET_NAME
from roll.web.server import MAX_BODY, create_app, prepare
from tests.support import PUBLIC, server_settings, sign_in


def jpeg(color="red"):
    out = io.BytesIO()
    Image.new("RGB", (60, 40), color).save(out, "JPEG")
    return out.getvalue()


def encoded(data):
    return base64.b64encode(data).decode()


class ServerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        data = self.base / "data"
        data.mkdir()
        settings = server_settings()
        prepare(data, settings)
        self.client = TestClient(create_app(data, 8000, settings), base_url=PUBLIC)
        self.addCleanup(self.client.close)
        user = sign_in(data, self.client, settings)
        self.root = accounts.archive(data, user, False)
        self.conn = db.connect(self.root)
        self.addCleanup(self.conn.close)

    def post(self, path, /, **data):
        return self.client.post(
            "/api/" + path, json=data, headers={"Origin": PUBLIC, "X-Roll": "1"}
        )

    def new_roll(self, data=None, **fields):
        return self.post(
            "import",
            image=encoded(data or jpeg()),
            **{
                "name": "Kyoto",
                "loaded_at": "2025-06-02",
                "film": "Gold",
                "film_iso": 200,
                "film_format": "35mm",
                "camera": "Pentax KM",
                **fields,
            },
        )

    def attach(self, roll_id, data):
        return self.post(f"rolls/{roll_id}/sheet", image=encoded(data))

    def served(self, roll_id):
        return self.client.get(f"/api/sheet/{roll_id}").content

    def sheet_files(self):
        return sorted(p.name for p in server_catalog.folder(self.root).iterdir())


class ServerModeTests(ServerCase):
    def test_delete_roll_with_its_uploaded_sheet(self):
        roll = self.new_roll().json()
        path = f"rolls/{roll['id']}/delete"
        self.assertEqual(self.post(path, revision=roll["revision"]).status_code, 200)
        self.assertEqual(self.sheet_files(), [])
        self.assertEqual(rolls.list_all(self.conn), [])

    def test_interrupted_delete_recovers_the_sheet_only_if_the_roll_survived(self):
        roll = self.new_roll().json()
        path = server_catalog.sheet_file(self.root, roll["id"])
        staged = path.with_suffix(".deleting")
        path.rename(staged)
        server_catalog.recover(self.conn, self.root)
        self.assertTrue(path.is_file())
        path.rename(staged)
        rolls.delete(self.conn, roll["id"])
        server_catalog.recover(self.conn, self.root)
        self.assertEqual(self.sheet_files(), [])

    def test_a_failing_disk_is_logged_and_not_described_to_the_user(self):
        roll_id = self.new_roll().json()["id"]
        sheets = server_catalog.folder(self.root)
        sheets.rename(sheets.with_name("moved"))
        sheets.touch()  # a file in place of the folder
        with self.assertLogs("roll.web.server", "ERROR") as logged:
            answer = self.attach(roll_id, jpeg("blue"))
        self.assertEqual(answer.status_code, 400)
        self.assertEqual(
            answer.json(),
            {"detail": "The server could not do this. Try again.", "reason": "server"},
        )
        self.assertIn(str(sheets), logged.output[0])

    def test_public_host_origin_and_no_server_paths(self):
        listed = self.client.get("/api/rolls").json()
        self.assertEqual((listed["remote"], listed["root"]), (True, None))
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        local = {"Host": "127.0.0.1:8000"}
        self.assertEqual(self.client.get("/health", headers=local).status_code, 403)
        refused = self.client.post(
            "/api/rolls",
            json=dict(film="HP5", camera="M6", loaded_at="2025-06-02"),
            headers={"Origin": "http://127.0.0.1:8000", "X-Roll": "1"},
        )
        self.assertEqual(refused.status_code, 403)
        roll = rolls.create(self.conn, film="HP5", camera="M6", loaded_at="2025-06-02")
        for path in ["pick", "scans", "preview", f"rolls/{roll.id}/scans"]:
            with self.subTest(path):
                answer = self.post(path, path=str(self.base))
                self.assertIn(answer.status_code, (404, 405))
        # Without an image this route is the upload, not a sheet build from scans.
        self.assertEqual(self.post(f"rolls/{roll.id}/sheet").status_code, 422)

    def test_body_limit_is_checked_before_the_body_is_used(self):
        with patch.object(server_catalog, "store") as store:
            answer = self.client.post(
                "/api/import",
                content=b"x" * (MAX_BODY + 1),
                headers={
                    "Origin": PUBLIC,
                    "X-Roll": "1",
                    "Content-Type": "application/json",
                },
            )
        self.assertEqual(answer.status_code, 413)
        store.assert_not_called()

    def test_import_attach_replace_and_edit(self):
        first = jpeg("red")
        made = self.new_roll(first, tags="city, CITY").json()
        self.assertEqual(
            (made["status"], made["sheet"], made["scans"], made["keywords"]),
            ("archived", True, False, ["CITY"]),
        )
        self.assertEqual(self.served(made["id"]), first)
        for image in ["not base64!", encoded(b"\x89PNG not a jpeg")]:
            with self.subTest(image=image[:8]):
                answer = self.post(
                    "import",
                    image=image,
                    name="Bad",
                    loaded_at="2025-06-03",
                    film="Gold",
                    camera="F3",
                )
                self.assertEqual(answer.status_code, 400)
        self.assertEqual(len(rolls.list_all(self.conn)), 1)
        self.assertEqual(self.sheet_files(), [f"{made['id']}.jpg"])

        loaded = self.post(
            "rolls",
            film="Metropolis",
            film_iso=100,
            film_format="35mm",
            camera="Pentax KM",
            loaded_at="2025-07-01",
        ).json()
        attached = self.attach(loaded["id"], jpeg("blue")).json()
        self.assertEqual((attached["status"], attached["sheet"]), ("archived", True))

        second = jpeg("green")
        self.attach(made["id"], second)
        self.assertEqual(self.served(made["id"]), second)
        # No scans on the server: new title fields keep the stored sheet as it is.
        edited = self.post(
            f"rolls/{made['id']}",
            loaded_at="2025-06-05",
            film="Portra",
            film_iso=400,
            film_format="120",
            camera="M6",
        ).json()
        self.assertEqual(
            (edited["film"], edited["sheet"]), ("Portra · ISO 400 · 120", True)
        )
        self.assertEqual(self.served(made["id"]), second)

    def test_scans_dir_is_never_read(self):
        folder = self.root / "2025" / "06-02"
        folder.mkdir(parents=True)
        (folder / SHEET_NAME).write_bytes(jpeg())
        (folder / "01.jpg").write_bytes(jpeg())
        roll = rolls.create(
            self.conn,
            film="Gold",
            camera="F3",
            loaded_at="2025-06-02",
            status="archived",
            scans_dir="2025/06-02",
        )
        [listed] = self.client.get("/api/rolls").json()["rolls"]
        self.assertEqual((listed["sheet"], listed["scans"]), (False, False))
        self.assertEqual(self.client.get(f"/api/sheet/{roll.id}").status_code, 404)

    def test_failed_replace_keeps_the_old_sheet_until_recovery(self):
        old, new = jpeg("red"), jpeg("blue")
        roll_id = self.new_roll(old).json()["id"]
        real = os.replace

        def fail_final(src, dst):
            if str(src).endswith(server_catalog.PENDING):
                raise OSError("disk full")
            real(src, dst)

        with patch.object(server_catalog.os, "replace", fail_final):
            self.assertEqual(self.attach(roll_id, new).status_code, 400)
        self.assertEqual(self.served(roll_id), old)
        server_catalog.recover(self.conn, self.root)
        self.assertEqual(self.served(roll_id), new)
        self.assertEqual(self.sheet_files(), [f"{roll_id}.jpg"])

    def test_failure_before_commit_leaves_nothing(self):
        missing = str(uuid.uuid4())
        self.assertEqual(self.attach(missing, jpeg()).status_code, 404)
        with patch.object(rolls, "create", side_effect=ValueError("no")):
            self.assertEqual(self.new_roll().status_code, 400)
        self.assertEqual(self.sheet_files(), [])

    def test_recover_finishes_committed_sheets_and_drops_the_rest(self):
        sheets = server_catalog.folder(self.root)
        sheets.mkdir(parents=True)
        loaded = rolls.create(
            self.conn, film="HP5", camera="M6", loaded_at="2025-06-02"
        )
        (sheets / f"{loaded.id}.jpg.new").write_bytes(jpeg())  # crash after the commit
        (sheets / f"{uuid.uuid4()}.jpg.new").write_bytes(jpeg())  # before the commit
        (sheets / ".tmp123.part").write_bytes(b"half")  # while writing
        server_catalog.recover(self.conn, self.root)
        self.assertEqual(self.sheet_files(), [f"{loaded.id}.jpg"])
        self.assertEqual(rolls.get(self.conn, loaded.id).status, "archived")


class PublishTests(unittest.TestCase):
    def test_publish_copies_the_catalog_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            archive = base / "archive"
            archive.mkdir()
            archive_db.create_archive(archive)
            folder = archive / "2025" / "06-02"
            folder.mkdir(parents=True)
            (folder / "01.jpg").write_bytes(jpeg("blue"))
            (folder / SHEET_NAME).write_bytes(jpeg("red"))
            with db.connect(archive) as conn:
                done = rolls.create(
                    conn,
                    film="Gold",
                    camera="F3",
                    loaded_at="2025-06-02",
                    status="archived",
                    scans_dir="2025/06-02",
                )
                loaded = rolls.create(
                    conn, film="HP5", camera="M6", loaded_at="2025-07-01"
                )
                stock.add(conn, "Metropolis", 2, "ISO 200")
                with transaction(conn):
                    dictionaries.ensure(conn, "cameras", "Pentax KM")
            conn.close()

            target = base / "published"
            self.assertEqual(server_catalog.publish(archive, target), (2, 1, 1))
            before = (target / ".roll/roll.db").read_bytes()
            with self.assertRaisesRegex(ValueError, "never overwrites"):
                server_catalog.publish(archive, target)
            self.assertEqual((target / ".roll/roll.db").read_bytes(), before)
            self.assertFalse((base / ".published.partial").exists())
            files = sorted(p.relative_to(target).as_posix() for p in target.rglob("*"))
            self.assertEqual(
                files,
                [
                    ".roll",
                    ".roll/roll.db",
                    ".roll/sheets",
                    f".roll/sheets/{done.id}.jpg",
                ],
            )
            self.assertEqual(
                (target / f".roll/sheets/{done.id}.jpg").read_bytes(),
                (folder / SHEET_NAME).read_bytes(),
            )
            # The published catalog becomes the owner's on their first sign-in.
            settings = server_settings(owner_id=7)
            prepare(target, settings)
            client = TestClient(create_app(target, 8000, settings), base_url=PUBLIC)
            owner = sign_in(target, client, settings, telegram_id=7)
            with client:
                listed = {r["id"]: r for r in client.get("/api/rolls").json()["rolls"]}
                shelf = client.get("/api/stock").json()
            self.assertEqual(listed.keys(), {done.id, loaded.id})
            self.assertTrue(listed[done.id]["sheet"])
            self.assertEqual(shelf["cameras"], ["F3", "M6", "Pentax KM"])
            self.assertEqual(
                [(i["film"], i["quantity"], i["comment"]) for i in shelf["stock"]],
                [("Metropolis", 2, "ISO 200")],
            )
            self.assertFalse((target / ".roll").exists())
            self.assertTrue((target / "users" / owner.id / ".roll/roll.db").is_file())


if __name__ == "__main__":
    unittest.main()
