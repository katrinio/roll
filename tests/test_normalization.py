from __future__ import annotations

import tempfile
from pathlib import Path
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
import os

from types import SimpleNamespace

import tests  # noqa: F401 - a temporary HOME, before Roll reads it
from roll.app.config import Config
from roll.app.archive.normalization import (
    apply_normalization_plan,
    apply_normalization_plans,
    build_photo_normalization_plan,
    NormalizationPlan,
    RenameRule,
)
from roll.app.diagnostics.doctor_output import _echo_block
from roll.app.archive.photo_dates import guess_archive_month
from roll.filesystem import build_archive_tree, count_photo_files
from roll.app.archive.normalize_commands import normalize as normalize_command
from roll.helpers.output import echo_lines
from roll.messages import Normalize


class NormalizationTests(unittest.TestCase):
    def test_apply_normalization_plan_renames_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            year = archive / "2025"
            roll = year / "10.19"
            roll.mkdir(parents=True)

            rule = RenameRule(folder=roll, target=year / "10-19")
            apply_normalization_plan(NormalizationPlan(archive, [rule], []))

            self.assertTrue((year / "10-19").exists())
            self.assertFalse(roll.exists())

    def test_guess_archive_month_uses_most_common_photo_month(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, timestamp in (
                ("a.jpg", 1711929600),
                ("b.jpg", 1711929600),
                ("c.jpg", 1709251200),
            ):
                path = folder / name
                path.write_bytes(b"")
                os.utime(path, (timestamp, timestamp))

            guess = guess_archive_month(folder)

            self.assertIsNotNone(guess)
            self.assertEqual(guess.month_key, "2024-04")
            self.assertEqual(guess.confidence, 2)

    def test_build_photo_normalization_plan_uses_photo_month(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            folder = archive / "Фото"
            folder.mkdir()
            for name, timestamp in (
                ("a.jpg", 1711929600),
                ("b.jpg", 1711929600),
                ("c.jpg", 1709251200),
            ):
                path = folder / name
                path.write_bytes(b"")
                os.utime(path, (timestamp, timestamp))

            plan = build_photo_normalization_plan(archive)

            self.assertEqual(len(plan.rules), 1)
            self.assertEqual(plan.rules[0].folder, folder)
            self.assertEqual(plan.rules[0].target, archive / "2024" / "04-01")

    def test_apply_normalization_plans_creates_target_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            source = archive / "Фото"
            source.mkdir()
            plan = NormalizationPlan(
                archive=archive,
                rules=[RenameRule(folder=source, target=archive / "2023" / "09-01")],
                conflicts=[],
            )

            apply_normalization_plans([plan])

            self.assertTrue((archive / "2023").exists())
            self.assertTrue((archive / "2023" / "09-01").exists())

    def test_photo_normalize_prompts_are_localized_and_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp).resolve()
            folders = [archive / "4770", archive / "4771"]
            for folder in folders:
                folder.mkdir()

            prompts: list[str] = []
            confirms: list[str] = []

            def record_prompt(text: str, *args, **kwargs):
                prompts.append(text)
                if "Month" in text or "Месяц" in text:
                    return "09" if "4770" in text else "03"
                if "Year" in text or "Год" in text:
                    return "2023"
                return "y"

            def record_confirm(text: str, *args, **kwargs):
                confirms.append(text)
                return len(confirms) > 1

            with (
                patch(
                    "roll.app.archive.normalize_cli.guess_archive_year",
                    return_value=2023,
                ),
                patch(
                    "roll.app.archive.normalize_cli._photo_folders",
                    return_value=folders,
                ),
                patch(
                    "roll.app.archive.normalize_cli.typer.confirm",
                    side_effect=record_confirm,
                ),
                patch(
                    "roll.app.archive.normalize_cli.typer.prompt",
                    side_effect=record_prompt,
                ),
                patch(
                    "roll.app.archive.normalize_commands.require_config",
                    return_value=Config(archives=[archive]),
                ),
                patch(
                    "roll.app.archive.normalize_commands.require_current_archive",
                    return_value=archive,
                ),
            ):
                normalize_command(False, True)

            self.assertTrue(any("Year 2023 correct" in item for item in confirms))
            self.assertTrue(any("Month for 4770 [01-12]" in item for item in prompts))
            self.assertTrue(any("Month for 4771 [01-12]" in item for item in prompts))
            self.assertTrue(all("::" not in item for item in prompts))
            self.assertTrue(all("::" not in item for item in confirms))

    def test_echo_lines_renders_message_locale(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            echo_lines([Normalize.HEADER])

        self.assertEqual(buffer.getvalue().strip(), "Archive normalization")

    def test_doctor_renders_single_warning_once(self) -> None:
        with (
            patch("roll.app.diagnostics.doctor_output.echo") as echo_mock,
            patch(
                "roll.app.diagnostics.doctor_output.highlight_cli_names",
                side_effect=lambda value: value,
            ),
        ):
            _echo_block(
                "WARN:",
                ["keywords.txt is not canonical:"],
                {"keywords.txt is not canonical:": ["/tmp/keywords.txt"]},
            )

        rendered = [call.args[0] for call in echo_mock.call_args_list]
        self.assertEqual(
            rendered,
            [
                "WARN: 1",
                "  keywords.txt is not canonical: /tmp/keywords.txt",
            ],
        )

    def test_count_roll_statuses_groups_by_status(self) -> None:
        from roll.app.archive.stats import _count_statuses

        rolls = [
            SimpleNamespace(status=status)
            for status in ("loaded", "archived", "failed", "archived")
        ]

        self.assertEqual(
            _count_statuses(rolls),
            {"loaded": 1, "processing": 0, "archived": 2, "failed": 1},
        )

    def test_build_archive_tree_lists_years_and_rolls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)
            (archive / "2025" / "10-19").mkdir(parents=True)
            (archive / "2025" / "11-03").mkdir(parents=True)
            (archive / "2026" / "01-01").mkdir(parents=True)

            self.assertEqual(
                build_archive_tree(archive),
                ["2025", "  ├── 10-19", "  └── 11-03", "2026", "  └── 01-01"],
            )

    def test_count_photo_files_counts_common_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "a.jpg").write_text("", encoding="utf-8")
            (folder / "b.txt").write_text("", encoding="utf-8")
            (folder / "nested").mkdir()
            (folder / "nested" / "c.PNG").write_text("", encoding="utf-8")

            self.assertEqual(count_photo_files(folder), 2)
