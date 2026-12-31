from __future__ import annotations

from unittest.mock import patch

from roll.app.archive.batch import batch_rolls
from roll.app.archive.search import search_rolls_by_filters
from roll.app.flows.stock_edit import (
    _apply,
    _choose_roll,
    _prompt_roll_metadata,
    stock_choice_label,
)
from roll.app.flows.stock_lifecycle import _resolve_stock_choice
from roll.app.workspace import rolls, stock
from tests.support import ArchiveCase


class CliServiceTests(ArchiveCase):
    def roll(self, **values):
        defaults = dict(film="Kodak Gold 200", camera="Pentax Espio 150SL")
        return rolls.create(self.conn, **(defaults | values))

    def test_search_rolls_supports_filters_and_query(self) -> None:
        roll = self.roll(
            loaded_at="2025-10-19", features=["redscale"], keywords=["BEACH"]
        )
        self.roll(loaded_at="2024-10-19", keywords=["BEACH"])

        results = search_rolls_by_filters(
            [self.archive],
            year="2025",
            films=["kodak gold 200"],
            cameras=["Pentax Espio 150SL"],
            statuses=["loaded"],
            query="beach",
        )

        self.assertEqual([(a, r.id) for a, r in results], [(self.archive, roll.id)])

    def test_roll_choice_labels_stay_distinct(self) -> None:
        named = self.roll(loaded_at="2025-10-19", name="Kyoto")
        first = self.roll(loaded_at="2025-10-19")
        second = self.roll(loaded_at="2025-10-19")
        choices = [named, first, second]
        seen = []

        def fake_prompt(*args, **kwargs):
            return "3"

        with (
            patch("roll.app.flows.stock_edit.prompt", side_effect=fake_prompt),
            patch("roll.app.flows.stock_edit.echo_lines", side_effect=seen.extend),
        ):
            self.assertEqual(_choose_roll(choices).id, second.id)

        listed = [line for line in seen if "Kodak Gold 200" in line]
        self.assertEqual(len(set(listed)), 2)
        self.assertTrue(any("Kyoto (loaded)" in line for line in seen))

    def test_roll_edit_saves_all_metadata_fields(self) -> None:
        roll = self.roll(
            loaded_at="2025-10-19", features=["redscale"], keywords=["FRIENDS"]
        )
        prompts = iter(
            [
                "Kodak ColorPlus",
                "200",  # a new film: its ISO and format (1, 35mm)
                "1",
                "Pentax K1000",
                "2",
                "push +1, expired",
                "summer, beach",
                "2",
                "2",
                "1",
            ]
        )
        with patch(
            "roll.app.flows.stock_edit.prompt",
            side_effect=lambda *a, **k: next(prompts),
        ):
            changes = _prompt_roll_metadata(self.conn, roll)
        updated = _apply(self.conn, roll, changes)

        self.assertEqual(updated.film, "Kodak ColorPlus · ISO 200 · 35mm")
        self.assertEqual(updated.camera, "Pentax K1000")
        self.assertEqual(updated.status, "processing")
        self.assertEqual(updated.features, ["expired", "push +1", "redscale"])
        self.assertEqual(updated.keywords, ["BEACH", "FRIENDS", "SUMMER"])
        self.assertEqual(
            (updated.original_source, updated.digital_copy, updated.original_status),
            ("slide", "photo", "present"),
        )

    def test_roll_edit_is_all_or_nothing(self) -> None:
        roll = rolls.set_status(
            self.conn, self.roll(loaded_at="2025-10-19").id, "failed"
        )
        changes = dict(
            film="Other",
            camera=roll.camera,
            status="archived",  # it failed while loaded
            features=[],
            keywords=["NEW"],
            original_source="slide",
            digital_copy="unknown",
            original_status="unknown",
        )
        with self.assertRaises(ValueError):
            _apply(self.conn, roll, changes)
        self.assertEqual(rolls.get(self.conn, roll.id), roll)

    def test_batch_rolls_filters_by_year_and_film(self) -> None:
        first = self.roll(loaded_at="2025-10-19")
        second = self.roll(loaded_at="2025-10-20", film="Ilford HP5 Plus")
        third = self.roll(loaded_at="2024-09-01")

        with patch("roll.app.archive.batch.typer.confirm", return_value=True):
            changed = batch_rolls(
                [self.archive],
                year="2025",
                films=["Kodak Gold 200"],
                set_camera="Pentax K1000",
                add_tags=["night"],
            )

        self.assertEqual(changed, 1)
        cameras = {r.id: (r.camera, r.keywords) for r in rolls.list_all(self.conn)}
        self.assertEqual(cameras[first.id], ("Pentax K1000", ["NIGHT"]))
        self.assertEqual(cameras[second.id], ("Pentax Espio 150SL", []))
        self.assertEqual(cameras[third.id], ("Pentax Espio 150SL", []))

    def test_stock_choice_tells_positions_of_one_film_apart(self) -> None:
        stock.add(self.conn, "Kodak Gold 200", 3)
        stock.add(self.conn, "Kodak Gold 200", 1, "Expired in 2022")
        stock.add(self.conn, "Ilford HP5", 1)
        items = stock.items(self.conn)
        expired = next(item for item in items if item.comment)

        self.assertIsNone(_resolve_stock_choice(items, "Kodak Gold 200"))
        self.assertEqual(
            _resolve_stock_choice(items, stock_choice_label(expired)), expired
        )
        self.assertEqual(_resolve_stock_choice(items, "expired"), expired)
        self.assertEqual(_resolve_stock_choice(items, "hp5").film, "Ilford HP5")
