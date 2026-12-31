from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest


import tests  # noqa: F401 - a temporary HOME, before Roll reads it

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
CLI_ENTRY = "from roll.cli import app; app()"


class CliSmokeTests(unittest.TestCase):
    def test_root_help(self) -> None:
        result = self._run("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("stock", self._output(result))
        self.assertIn("features", self._output(result))

    def test_stock_help(self) -> None:
        result = self._run("stock", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("add", self._output(result))
        self.assertIn("load", self._output(result))

    def test_features_help(self) -> None:
        result = self._run("features", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("add", self._output(result))

    def test_batch_help(self) -> None:
        result = self._run("batch", "--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("process", self._output(result))

    def test_init_creates_workspace(self) -> None:
        with (
            tempfile.TemporaryDirectory() as home,
            tempfile.TemporaryDirectory() as tmp,
        ):
            env = os.environ.copy()
            env["HOME"] = home
            archive = Path(tmp) / "archive"
            archive.mkdir()

            result = subprocess.run(
                [PYTHON, "-c", CLI_ENTRY, "init", str(archive)],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0)
            self.assertTrue((archive / ".roll" / "roll.db").is_file())
            self.assertFalse((archive / ".roll" / "stock.toml").exists())

    def test_legacy_archive_is_migrated_before_use(self) -> None:
        from tests.test_archive_db import legacy_archive

        with (
            tempfile.TemporaryDirectory() as home,
            tempfile.TemporaryDirectory() as tmp,
        ):
            env = os.environ.copy()
            env["HOME"] = home
            archive = legacy_archive(Path(tmp))

            def run(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [PYTHON, "-c", CLI_ENTRY, *args],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            init = run("init", str(archive))
            self.assertEqual(init.returncode, 1)
            self.assertIn("rl migrate", self._output(init))
            status = run("status")
            self.assertEqual(status.returncode, 1)
            self.assertIn("rl migrate", self._output(status))

            self.assertEqual(run("migrate", "--dry-run").returncode, 0)
            self.assertFalse((archive / ".roll" / "roll.db").exists())
            migrate = run("migrate")
            self.assertEqual(migrate.returncode, 0, self._output(migrate))
            self.assertIn("Rolls: 2", self._output(migrate))
            for command in ["migrate", "backup", "export"]:
                with self.subTest(command):
                    result = run(command)
                    self.assertEqual(result.returncode, 0, self._output(result))

    def test_stats_help(self) -> None:
        for lang, year, verbose in (
            (None, "Year:", "Show all values"),
            ("RU", "Год:", "Показать все значения"),
        ):
            with self.subTest(lang=lang):
                result = self._run("stats", "--help", lang=lang)
                self.assertEqual(result.returncode, 0)
                self.assertIn(year, self._output(result))
                self.assertIn(verbose, self._output(result))

    def _run(
        self, *args: str, lang: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        with tempfile.TemporaryDirectory() as home:
            env["HOME"] = home
            if lang:
                config = Path(home) / ".config/roll/config.toml"
                config.parent.mkdir(parents=True)
                config.write_text(f'lang = "{lang}"', encoding="utf-8")
            return subprocess.run(
                [PYTHON, "-c", CLI_ENTRY, *args],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

    def _output(self, result: subprocess.CompletedProcess[str]) -> str:
        return result.stdout + result.stderr
