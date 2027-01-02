"""The API of Add roll, for new film and film from the Fridge."""

import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from roll.app.workspace import equipment, rolls, server_catalog, stock
from tests.integration.test_server import ServerCase, encoded, jpeg

FILM = dict(film="Gold", film_iso=200, film_format="35mm")
LABEL = "Gold · ISO 200 · 35mm"
DATE = "2025-06-02"


class ApiTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.item = stock.add(self.conn, ("Gold", (200, 200), "35mm"), 3, "Expired").id

    def quantity(self):
        return sum(item.quantity for item in stock.items(self.conn))

    def state(self):
        folder = server_catalog.folder(self.root)
        sheets = {p.name: p.read_bytes() for p in folder.glob("*")}
        return rolls.list_all(self.conn), stock.items(self.conn), sheets

    def take(self, **data):
        values = dict(image=encoded(jpeg()), camera="F3", loaded_at=DATE)
        return self.post(f"stock/{self.item}/import", **(values | data))

    def add_sheet(self, roll, data=None, **seen):
        shown = {k: getattr(roll, k) for k in ("status", "loaded_at", "film", "camera")}
        return self.post(
            f"rolls/{roll.id}/sheet",
            image=encoded(data or jpeg()),
            seen=shown | seen,
        )

    def test_a_film_of_the_stock_becomes_an_archived_roll(self):
        made = self.take(name="Kyoto", tags="city").json()
        roll = rolls.get(self.conn, made["id"])
        self.assertEqual(
            (roll.status, roll.film, roll.camera, roll.name, roll.comment, roll.keywords),
            ("archived", LABEL, "F3", "Kyoto", "Expired", ["CITY"]),
        )  # fmt: skip
        self.assertEqual(self.served(roll.id), jpeg())
        self.assertEqual(self.quantity(), 2)
        self.assertIsNone(
            rolls.get(self.conn, self.take(keep_comment=False).json()["id"]).comment
        )
        self.take()
        self.assertEqual(stock.items(self.conn), [])
        self.assertEqual(self.take().status_code, 409)

    def test_other_ways_to_add_a_roll_leave_the_stock(self):
        self.assertEqual(self.new_roll().status_code, 200)
        answer = self.post("rolls", **FILM, camera="F3", loaded_at=DATE)
        self.assertEqual(answer.json()["status"], "loaded")
        self.assertEqual(self.quantity(), 3)

    def test_a_failure_takes_nothing_and_leaves_no_roll(self):
        before = self.state()
        full = OSError(28, "No space left on device")
        for name, data, broken in (
            ("not a JPEG", dict(image=encoded(b"text")), None),
            ("bad date", dict(loaded_at="yesterday"), None),
            ("no camera", dict(camera=" "), None),
            ("disk full", {}, patch.object(server_catalog, "NamedTemporaryFile", side_effect=full)),
            ("sheet not placed", {}, patch.object(server_catalog.os, "replace", side_effect=full)),
        ):  # fmt: skip
            with self.subTest(name):
                if broken:
                    with broken:
                        answer = self.take(**data)
                else:
                    answer = self.take(**data)
                self.assertEqual(answer.status_code, 400)
                self.assertEqual(self.state(), before)

    def test_a_failed_film_is_not_offered_for_import(self):
        self.item = stock.fail(self.conn, self.item, "Torn").id
        before = self.state()
        self.assertEqual(self.take().status_code, 409)
        self.assertEqual(self.state(), before)

    def requests(self):
        common = dict(camera="F3", loaded_at=DATE)
        sheet = dict(image=encoded(jpeg()))
        return (
            ("rolls", FILM | common),
            (f"stock/{self.item}/load", common),
            ("import", FILM | common | sheet),
            (f"stock/{self.item}/import", common | sheet),
        )

    def test_the_same_request_makes_one_roll(self):
        for path, data in self.requests():
            with self.subTest(path):
                request = str(uuid.uuid4())
                first = self.post(path, **data, request_id=request)
                self.assertEqual(first.status_code, 200)
                saved = self.state()
                again = self.post(path, **data, request_id=request)
                self.assertEqual((again.status_code, again.json()), (200, first.json()))
                self.assertEqual(self.state(), saved)
                # Changed since in Edit roll: still the same roll, as it is now.
                self.post(f"rolls/{first.json()['id']}", name="Trip")
                again = self.post(path, **data, request_id=request)
                self.assertEqual(again.json()["name"], "Trip")

    def test_the_same_id_with_other_data_is_refused(self):
        second = stock.add(self.conn, ("Gold", (200, 200), "35mm"), 5, "Fresh").id
        for path, data in self.requests():
            request = str(uuid.uuid4())
            made = self.post(path, **data, request_id=request).json()["id"]
            saved = self.state()
            others = [
                (path, data | dict(camera="M6")),
                (path, data | dict(loaded_at="2025-06-03")),
                (path, data | dict(lenses=["Helios"])),
            ]
            if path.startswith("stock"):  # the same form for another film
                others.append((path.replace(f"/{self.item}/", f"/{second}/"), data))
            if "image" in data:
                others.append((path, data | dict(image=encoded(jpeg("blue")))))
                others.append((path, data | dict(tags="city")))
                # The same form for a film of the Fridge and for a new one.
                other = "import" if path != "import" else f"stock/{self.item}/import"
                sent = {k: v for k, v in data.items() if k not in FILM}
                others.append((other, sent | (FILM if other == "import" else {})))
            for address, body in others:
                with self.subTest(path, address=address):
                    answer = self.post(address, **body, request_id=request)
                    self.assertEqual(answer.status_code, 409)
                    self.assertEqual(answer.json()["reason"], "conflict")
                    self.assertEqual(answer.json()["saved"], made)
                    self.assertEqual(self.state(), saved)

    def test_requests_at_the_same_time(self):
        def together(ids):
            with ThreadPoolExecutor(len(ids)) as pool:
                return list(pool.map(lambda request: self.take(request_id=request), ids))  # fmt: skip

        answers = together([str(uuid.uuid4())] * 6)
        self.assertEqual({a.status_code for a in answers}, {200})
        self.assertEqual(len({a.json()["id"] for a in answers}), 1)
        self.assertEqual((len(rolls.list_all(self.conn)), self.quantity()), (1, 2))
        # Six people's worth of requests for the last two films.
        answers = together([str(uuid.uuid4()) for _ in range(6)])
        self.assertEqual(
            sorted(a.status_code for a in answers), [200, 200, 409, 409, 409, 409]
        )
        self.assertEqual((len(rolls.list_all(self.conn)), self.quantity()), (3, 0))
        self.assertEqual(len(self.sheet_files()), 3)

    def fail_last_step(self):
        real = os.replace

        def replace(src, dst):
            if str(src).endswith(server_catalog.PENDING):
                raise OSError("disk full")
            real(src, dst)

        return patch.object(server_catalog.os, "replace", replace)

    def test_a_repeat_finishes_a_sheet_that_waits_for_its_last_step(self):
        request = str(uuid.uuid4())
        with self.fail_last_step():
            self.assertEqual(self.take(request_id=request).status_code, 400)
        made = self.take(request_id=request).json()
        self.assertTrue(made["sheet"])
        self.assertEqual(self.sheet_files(), [f"{made['id']}.jpg"])
        self.assertEqual(self.quantity(), 2)

        roll = rolls.create(self.conn, film=LABEL, camera="F3", loaded_at=DATE)
        with self.fail_last_step():
            self.assertEqual(self.add_sheet(roll).status_code, 400)
        self.assertTrue(self.add_sheet(roll).json()["sheet"])
        self.assertEqual(len(self.sheet_files()), 2)

    def test_scans_for_a_roll_keep_its_id_and_metadata(self):
        equipment.ensure_lens(self.conn, "Helios", "58", "2", "M42", new=True)
        lens = equipment.lenses(self.conn)[0]["label"]
        for status in ("loaded", "processing"):
            with self.subTest(status):
                roll = rolls.create(
                    self.conn, film=LABEL, camera="F3", loaded_at=DATE, status=status, name="Kyoto",
                    comment="Box 3", lenses=[lens], keywords=["city"], original_source="Lab",
                )  # fmt: skip
                count = len(rolls.list_all(self.conn))
                self.assertEqual(self.add_sheet(roll).json()["id"], roll.id)
                saved = rolls.get(self.conn, roll.id)
                changed = {
                    name
                    for name, value in vars(roll).items()
                    if value != getattr(saved, name)
                }
                self.assertEqual(changed - {"updated_at"}, {"status"})
                self.assertEqual(saved.status, "archived")
                self.assertEqual(len(rolls.list_all(self.conn)), count)
                self.assertEqual(self.quantity(), 3)
                # The answer was lost: the same sheet again is not an error.
                self.assertEqual(self.add_sheet(roll).json()["status"], "archived")

    def test_scans_for_a_roll_with_the_longest_names(self):
        film = dict(film="G" * 512, film_iso=200, film_format="35mm")
        made = self.post("rolls", **film, camera="F" * 512, loaded_at=DATE).json()
        answer = self.add_sheet(rolls.get(self.conn, made["id"]))
        self.assertEqual(answer.status_code, 200, answer.text)

    def test_a_roll_changed_meanwhile_takes_no_sheet(self):
        changes = (
            lambda roll: rolls.set_status(self.conn, roll.id, "failed"),
            lambda roll: rolls.update(self.conn, roll.id, camera="M6"),
            lambda roll: self.add_sheet(roll, jpeg("blue")),
        )
        for number, change in enumerate(changes):
            with self.subTest(number):
                roll = rolls.create(self.conn, film=LABEL, camera="F3", loaded_at=DATE)
                change(roll)
                before = self.state()
                answer = self.add_sheet(roll)
                self.assertEqual(answer.status_code, 409)
                self.assertEqual(answer.json()["reason"], "conflict")
                self.assertEqual(self.state(), before)


if __name__ == "__main__":
    unittest.main()
