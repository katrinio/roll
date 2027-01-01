import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import tests
from tests.support import ROOT

# What a careless test would do: save a config without patching anything.
SAVE = """
from roll.app.config import CONFIG_FILE, Config, save_config
save_config(Config([]))
print(CONFIG_FILE)
"""


class IsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / ".config/roll/config.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text("the config of the user")

    def run_code(self, code):
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=os.environ | {"HOME": str(self.home)},
            text=True,
            capture_output=True,
        )

    def test_a_test_cannot_reach_the_config_of_the_user(self):
        done = self.run_code("import tests" + SAVE)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(str(self.home), done.stdout)
        self.assertEqual(self.config.read_text(), "the config of the user")

    def test_roll_loaded_before_the_tests_stops_the_run(self):
        done = self.run_code("import roll.app.config; import tests")
        self.assertIn("Import tests before roll", done.stderr)

    def test_every_test_module_has_the_temporary_home(self):
        self.assertEqual(os.environ["HOME"], tests._home.name)
        modules = list((ROOT / "tests").rglob("test_*.py"))
        self.assertIn(Path(__file__), modules)
        for path in modules:
            with self.subTest(path.name):
                self.assertRegex(path.read_text(), r"(?m)^(from tests|import tests\b)")

    def test_every_test_module_is_in_a_folder_that_gives_it_a_marker(self):
        self.assertEqual(list((ROOT / "tests").glob("test_*.py")), [])


if __name__ == "__main__":
    unittest.main()
