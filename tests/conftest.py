import os

import pytest

from tests.support import ROOT


def pytest_collection_modifyitems(items):
    """The folder of a test is its marker."""
    for item in items:
        folder, *rest = item.path.relative_to(ROOT / "tests").parts
        if rest:
            item.add_marker(folder)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item):
    """Tests skip when a tool is missing. CI has them all, so there a skip is a failure."""
    report = yield
    item.failed = getattr(item, "failed", False) or report.failed  # read by fixtures
    if report.skipped and os.environ.get("CI"):
        report.outcome = "failed"
        report.longrepr = f"Skipped in CI: {report.longrepr[2]}"
    return report
