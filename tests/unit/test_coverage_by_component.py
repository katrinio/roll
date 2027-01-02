import subprocess
import sys
from pathlib import Path

import pytest

from scripts.coverage_by_component import OWNERS, SOURCE, owner, table
from tests.support import ROOT

FILMS = "src/roll/app/workspace/films.py"
STOCK = "src/roll/app/workspace/stock.py"
LOCK = "src/roll/app/workspace/lock.py"


@pytest.fixture
def report(tmp_path):
    """Writes a coverage.xml from (filename, hits of its lines, branches of its first line)."""

    def write(*files, **totals) -> Path:
        classes, sums = "", [0, 0, 0, 0]
        for name, hits, (taken, branches) in files:
            lines = ""
            for number, hit in enumerate(hits, 1):
                branch = (
                    f' branch="true" condition-coverage="0% ({taken}/{branches})"'
                    if branches and number == 1
                    else ""
                )
                lines += f'<line number="{number}" hits="{hit}"{branch}/>'
            classes += f'<class filename="{name}"><lines>{lines}</lines></class>'
            added = (sum(map(bool, hits)), len(hits), taken, branches)
            sums = [old + new for old, new in zip(sums, added)]
        names = ("lines_covered", "lines_valid", "branches_covered", "branches_valid")
        root = " ".join(
            f'{name.replace("_", "-")}="{value}"'
            for name, value in (dict(zip(names, sums)) | totals).items()
        )
        path = tmp_path / "coverage.xml"
        path.write_text(f"<coverage {root}>{classes}</coverage>", encoding="utf-8")
        return path

    return write


def cells(text: str, component: str) -> list[str]:
    (line,) = [x for x in text.splitlines() if x.startswith(f"| {component} |")]
    return line.strip("| ").split(" | ")[1:]


def test_a_component_adds_up_lines_and_branches_of_its_files(report):
    # The average of the two files would be 50 % of the lines.
    text = table(report((FILMS, [1] * 9, (3, 4)), (STOCK, [0], (0, 0))))
    assert cells(text, "Film Stock") == ["85.71 %", "90.00 %", "1", "75.00 %", "1"]
    assert cells(text, "**All**") == cells(text, "Film Stock")


def test_nothing_to_count_is_not_a_percentage(report):
    text = table(report((LOCK, [1, 0], (0, 0))))
    assert cells(text, "Mechanisms of Core") == ["50.00 %", "50.00 %", "1", "–", "0"]
    assert cells(text, "Rolls") == ["–", "–", "0", "–", "0"]


@pytest.mark.parametrize(
    "files, totals, message",
    [
        ([("src/roll/app/workspace/new.py", [1], (0, 0))], {}, "workspace/new.py"),
        ([("src/roll/new/module.py", [1], (0, 0))], {}, "new/module.py"),
        ([(FILMS, [1], (0, 0)), (FILMS, [1], (0, 0))], {}, "Counted twice"),
        ([(FILMS, [1], (0, 0))], {"lines_valid": 2}, "lines-valid"),
        ([(FILMS, [1], (1, 2))], {"branches_covered": 2}, "branches-covered"),
    ],
)
def test_a_report_that_does_not_add_up_is_refused(report, files, totals, message):
    with pytest.raises(ValueError, match=message):
        table(report(*files, **totals))


def test_every_module_has_a_component_and_every_entry_a_module():
    source = ROOT / SOURCE
    modules = {p.relative_to(source).as_posix() for p in source.rglob("*.py")}
    assert [name for name in sorted(modules) if owner(SOURCE + name) is None] == []
    modules.add("_version.py")  # written by the build, not in git
    assert [
        place
        for place in OWNERS
        if not any(
            m == place or place.endswith("/") and m.startswith(place) for m in modules
        )
    ] == []


def test_the_command_prints_the_table_or_fails_with_the_reason(report):
    script = [sys.executable, str(ROOT / "scripts" / "coverage_by_component.py")]
    good = report((FILMS, [1], (0, 0)))
    done = subprocess.run([*script, good], capture_output=True, text=True)
    assert done.returncode == 0
    assert cells(done.stdout, "Film Stock")[0] == "100.00 %"
    missing = subprocess.run([*script, "missing.xml"], capture_output=True, text=True)
    assert missing.returncode == 1
    assert "missing.xml" in missing.stderr and "Traceback" not in missing.stderr
