"""The borders of Core, web and CLI: docs/design-web-first.md, rules 1 and 2."""

import ast
import unittest
from importlib.util import resolve_name
from pathlib import Path

import roll

SRC = Path(roll.__file__).parent.parent
CORE = ("roll.app.workspace",)
WEB = ("roll.web",)
SHARED = ("roll.messages", "roll.filesystem", "roll.version", "roll._version")
TERMINAL = ("typer", "click", "prompt_toolkit")


def inside(name: str, packages: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in packages)


def imports(path: Path, module: str):
    """Everything a file imports, also inside functions."""
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            # `from roll import web` imports roll.web.
            yield from (f"{source}.{alias.name}" for alias in node.names)


def violation(module: str, name: str) -> bool:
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


class BorderTests(unittest.TestCase):
    def test_no_import_crosses_a_border(self):
        found = []
        for path in sorted((SRC / "roll").rglob("*.py")):
            parts = path.relative_to(SRC).with_suffix("").parts
            module = ".".join(parts).removesuffix(".__init__")
            found += [
                f"{module} imports {name}"
                for name in imports(path, module)
                if violation(module, name)
            ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
