"""Free-text search follows one rule in rl search and in the browser (static/search.js)."""

import json
import subprocess
import unittest

from roll.app.archive.search import search_rolls_by_filters
from roll.app.workspace import rolls
from tests.support import ArchiveCase
from tests.test_tiff_decoder import NODE, ROOT, node_available

SCRIPT = ROOT / "src" / "roll" / "web" / "static" / "search.js"
ROLL = {
    "name": "Winter walk",
    "loaded_at": "2024-01-14",
    "film": "Ilford HP5",
    "camera": "Leica M6",
    "keywords": ["CITY"],
    "comment": "Pushed one stop",
    "lenses": ["Zoom · 35-70mm · f/3.5-4.5"],
}
CASES = {
    "leica hp5": True,
    "hp5 leica": True,
    "  WINT   2024-01 city ": True,
    "pushed leica": True,
    "": True,
    "zoom 35–70 mm": True,  # as the web shows it
    "f/3.5–4.5": True,
    "35-70mm": True,
    "leica portra": False,
}


class SearchTests(ArchiveCase):
    def test_command_line(self):
        rolls.create(self.conn, **ROLL)
        for query, expected in CASES.items():
            with self.subTest(query=query):
                found = search_rolls_by_filters([self.archive], query=query)
                self.assertEqual(bool(found), expected)

    @unittest.skipUnless(node_available(), "Node is not installed")
    def test_browser(self):
        code = (
            "const [script, roll, queries] = process.argv.slice(1);"
            "const { matchesQuery } = require(script);"
            "console.log(JSON.stringify(JSON.parse(queries).map((q) => matchesQuery(JSON.parse(roll), q))))"
        )
        roll = {**ROLL, "features": []}
        out = subprocess.run(
            [NODE, "-e", code, SCRIPT, json.dumps(roll), json.dumps(list(CASES))],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(dict(zip(CASES, json.loads(out))), CASES)
