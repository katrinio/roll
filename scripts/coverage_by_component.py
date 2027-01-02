"""Coverage by domain component as a Markdown table, from a finished coverage.xml.

Usage: python scripts/coverage_by_component.py test-results/coverage.xml
It runs no tests and has no threshold of its own. See docs/development.md."""

import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

SOURCE = "src/roll/"
# Files, and folders with a slash at the end. Each module of Core is named: a new one has no
# component until someone decides it, here and in docs/architecture.md.
OWNERS = {
    "app/workspace/films.py": "Film Stock",
    "app/workspace/stock.py": "Film Stock",
    "app/workspace/equipment.py": "Equipment",
    "app/workspace/rolls.py": "Rolls",
    "app/workspace/statuses.py": "Rolls",
    "app/workspace/scans.py": "Scans & Sheets",
    "app/workspace/sheets.py": "Scans & Sheets",
    # Its publish() belongs to Portability, but a file is counted once and as a whole.
    "app/workspace/server_catalog.py": "Scans & Sheets",
    "app/workspace/archive_db.py": "Portability",
    "app/workspace/legacy.py": "Portability",
    "app/workspace/accounts.py": "Accounts",
    "app/workspace/__init__.py": "Mechanisms of Core",
    "app/workspace/db.py": "Mechanisms of Core",
    "app/workspace/dictionaries.py": "Mechanisms of Core",
    "app/workspace/lock.py": "Mechanisms of Core",
    "web/": "Web",
    "__main__.py": "CLI",
    "cli.py": "CLI",
    "app/config.py": "CLI",
    "app/root_commands.py": "CLI",
    "app/archive/": "CLI",
    "app/diagnostics/": "CLI",
    "app/flows/": "CLI",
    "helpers/": "CLI",
    "__init__.py": "Shared base",
    "_version.py": "Shared base",
    "filesystem.py": "Shared base",
    "version.py": "Shared base",
    "messages/": "Shared base",
}
TOTALS = ("lines-covered", "lines-valid", "branches-covered", "branches-valid")


def owner(filename: str) -> str | None:
    path = filename.removeprefix(SOURCE)
    for place, name in OWNERS.items():
        if path == place or (place.endswith("/") and path.startswith(place)):
            return name
    return None


def count(file: ElementTree.Element) -> Counter[str]:
    found: Counter[str] = Counter()
    for line in file.iterfind("lines/line"):
        found["lines-valid"] += 1
        found["lines-covered"] += line.get("hits") != "0"
        if line.get("branch") == "true":  # condition-coverage="50% (1/2)"
            part = line.get("condition-coverage", "").partition("(")[2].rstrip(")")
            covered, _, valid = part.partition("/")
            found["branches-covered"] += int(covered)
            found["branches-valid"] += int(valid)
    return found


def read(report: Path) -> dict[str, Counter[str]]:
    """The counts of each component. A report that does not add up is refused."""
    root = ElementTree.parse(report).getroot()
    files = list(root.iter("class"))
    names = [file.get("filename", "") for file in files]
    if unknown := [name for name in names if owner(name) is None]:
        raise ValueError(f"No component in OWNERS for: {', '.join(unknown)}")
    if twice := [name for name, times in Counter(names).items() if times > 1]:
        raise ValueError(f"Counted twice: {', '.join(twice)}")
    counts = {name: Counter[str]() for name in OWNERS.values()}
    for name, file in zip(names, files):
        counts[owner(name) or ""] += count(file)
    total = sum(counts.values(), Counter[str]())
    for key in TOTALS:
        if total[key] != int(root.get(key, -1)):
            raise ValueError(
                f"{key}: the files give {total[key]}, the report {root.get(key)}"
            )
    return counts


def percent(covered: int, valid: int) -> str:
    return f"{100 * covered / valid:.2f} %" if valid else "–"


def row(name: str, c: Counter[str]) -> str:
    lines, all_lines, branches, all_branches = (c[key] for key in TOTALS)
    cells = (
        name,
        percent(lines + branches, all_lines + all_branches),
        percent(lines, all_lines),
        all_lines - lines,
        percent(branches, all_branches),
        all_branches - branches,
    )
    return f"| {' | '.join(map(str, cells))} |"


def table(report: Path) -> str:
    counts = read(report)
    return "\n".join(
        [
            "| Component | Together | Lines | Lines missed | Branches | Branches missed |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
            *(row(name, found) for name, found in counts.items()),
            row("**All**", sum(counts.values(), Counter[str]())),
        ]
    )


if __name__ == "__main__":
    try:
        print("### Coverage by component\n")
        print(table(Path(sys.argv[1])))
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        sys.exit(f"Coverage by component: {exc}")
