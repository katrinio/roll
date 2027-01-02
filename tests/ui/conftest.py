"""The browser cases as fixtures, for tests written as functions."""

from contextlib import contextmanager

import pytest

from tests.support import running
from tests.ui import test_browser


@pytest.fixture(scope="module")
def chrome():
    """One browser for the tests of a file."""
    test_browser.BrowserCase.setUpClass()
    yield
    test_browser.BrowserCase.doClassCleanups()


@pytest.fixture
def open_case(chrome, request):
    """Starts the site and the page of a case. A failure leaves the same files as in a TestCase."""

    @contextmanager
    def opened(case):
        with running(case):
            failed = True  # unless the test gets to its end
            try:
                yield case
                failed = request.node.failed or case.crashes or case.refused
            finally:
                if failed:
                    name = request.node.nodeid.replace("/", ".").replace("::", ".")
                    case.keep_pages(name)

    return opened


@pytest.fixture
def site(open_case):
    """rl web with an empty archive."""
    with open_case(test_browser.FridgeCase()) as case:
        yield case
