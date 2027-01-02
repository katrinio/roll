"""The borders of Core, web and CLI: docs/design-web-first.md, rules 1 and 2.

The check reads import statements. It does not see importlib.import_module("roll.web"),
__import__() or code run in another process. src/roll has none of these for its own modules;
do not use them to cross a border."""

import ast
import tempfile
import unittest
from importlib.util import resolve_name
from pathlib import Path

import tests  # noqa: F401 - a temporary HOME, before Roll reads it
import roll

SRC = Path(roll.__file__).parent.parent
CORE = ("roll.app.workspace",)
WEB = ("roll.web",)
SHARED = ("roll.messages", "roll.filesystem", "roll.version", "roll._version")
TERMINAL = ("typer", "click", "prompt_toolkit")


def inside(name: str, packages: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in packages)


def imports(code: str, package: str):
    """Everything the code of a module in this package imports, also inside functions."""
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            # `from roll import web` imports roll.web.
            yield from (f"{source}.{alias.name}" for alias in node.names)


def crosses(module: str, name: str) -> bool:
    ours = inside(name, ("roll",))
    if inside(module, SHARED):
        allowed, libraries = SHARED, (*TERMINAL, "fastapi", "pydantic")
    elif inside(module, CORE):
        allowed, libraries = CORE + SHARED, (*TERMINAL, "fastapi", "pydantic")
    elif inside(module, WEB):
        allowed, libraries = WEB + CORE + SHARED, TERMINAL
    else:  # everything else is CLI; rl web and rl serve start the web
        starts = module == "roll.cli" and inside(name, ("roll.web.server",))
        return inside(name, WEB) and not starts
    return inside(name, libraries) or (ours and not inside(name, allowed))


def violations(root: Path) -> list[str]:
    found = []
    for path in sorted((root / "roll").rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        module = ".".join(parts).removesuffix(".__init__")
        package = module if path.stem == "__init__" else module.rpartition(".")[0]
        found += [
            f"{module} imports {name}"
            for name in imports(path.read_text(encoding="utf-8"), package)
            if crosses(module, name)
        ]
    return found


class BorderTests(unittest.TestCase):
    def test_no_import_crosses_a_border(self):
        self.assertEqual(violations(SRC), [])


class CheckTests(unittest.TestCase):
    """The check itself: a broken one would pass on any code."""

    def test_a_violation_is_found_in_any_form(self):
        for module, code in (
            # Core
            ("roll.app.workspace.rolls", "import typer"),
            ("roll.app.workspace.rolls", "import click.testing as t"),
            ("roll.app.workspace.rolls", "from prompt_toolkit import prompt"),
            ("roll.app.workspace.rolls", "from fastapi import FastAPI"),
            (
                "roll.app.workspace.rolls",
                "def f():\n    from pydantic import BaseModel",
            ),
            ("roll.app.workspace.rolls", "from roll.app import config"),
            ("roll.app.workspace.rolls", "from roll.helpers.output import echo_lines"),
            ("roll.app.workspace.rolls", "import json, roll.cli"),
            ("roll.app.workspace.rolls", "from ...web import web_rolls"),
            ("roll.app.workspace", "from ..archive import search"),
            # web
            ("roll.web.server", "from roll.app.archive.search import find_rolls"),
            ("roll.web.server", "from roll import cli"),
            (
                "roll.web.server",
                "try:\n    import typer\nexcept ImportError:\n    pass",
            ),
            # CLI
            ("roll.app.archive.search", "from roll.web.web_rolls import describe"),
            ("roll.app.archive.search", "from roll.web.server import serve"),
            ("roll.new_command", "from roll import web"),
            ("roll.cli", "from roll.web import auth"),
            # shared base
            ("roll.filesystem", "from roll.app.workspace import db"),
            ("roll.messages.cli", "import typer"),
            ("roll.version", "from roll.web import assets"),
        ):
            with self.subTest(module=module, code=code):
                self.assertEqual(len(self.check(module, code)), 1)

    def test_allowed_imports_pass(self):
        for module, code in (
            ("roll.app.workspace.rolls", "import sqlite3\nfrom PIL import Image"),
            ("roll.app.workspace.rolls", "from . import db\nfrom .db import now"),
            ("roll.app.workspace", "from . import db"),
            ("roll.app.workspace.rolls", "from roll.messages import Storage"),
            ("roll.web.server", "import fastapi, pydantic"),
            ("roll.web.server", "from roll.app.workspace import rolls"),
            ("roll.web.server", "from roll.web.auth import install"),
            ("roll.app.flows.stock", "import typer\nfrom roll.app import config"),
            ("roll.app.flows.stock", "from roll.app.workspace import stock"),
            ("roll.cli", "def web():\n    from roll.web.server import serve"),
            # Names that only start like a border.
            ("roll.app.flows.stock", "import roll.website"),
            ("roll.app.workspace.rolls", "import clickhouse"),
        ):
            with self.subTest(module=module, code=code):
                self.assertEqual(self.check(module, code), [])

    def check(self, module: str, code: str) -> list[str]:
        """What violations() finds when this module is the only file."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, *module.split("."))
            path = path / "__init__.py" if module in CORE else path.with_suffix(".py")
            path.parent.mkdir(parents=True)
            path.write_text(code, encoding="utf-8")
            return violations(Path(tmp))


if __name__ == "__main__":
    unittest.main()
