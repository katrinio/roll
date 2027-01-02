"""A field that the API does not know is refused, on every route of both modes."""

import re

import pytest
from fastapi.routing import APIRoute

from tests.integration.test_server import ServerCase
from tests.integration.test_web import WebCase
from tests.support import running


@pytest.fixture(params=[WebCase, ServerCase], ids=["rl web", "rl serve"])
def site(request):
    with running(request.param()) as case:
        yield case


def refused(answer):
    """The unknown fields of a 422. Required ones are missing too, so the status alone says nothing."""
    assert answer.status_code == 422
    errors = answer.json()["detail"]
    return [e["loc"][-1] for e in errors if e["type"] == "extra_forbidden"]


def test_an_unknown_field_is_refused(site, subtests):
    paths = [
        route.path
        for route in site.client.app.routes
        if isinstance(route, APIRoute) and route.body_field
    ]
    assert "/api/rolls" in paths
    for path in paths:
        # The event tells which model of /api/usage is meant.
        event = {"event": "settings_menu_opened"} if path == "/api/usage" else {}
        address = re.sub(r"{\w+}", "1", path).removeprefix("/api/")
        with subtests.test(path):
            answer = site.post(address, **event, misspelled=1)
            assert refused(answer) == ["misspelled"]


@pytest.mark.parametrize("site", [ServerCase], indirect=True)
def test_an_unknown_field_inside_another_is_refused(site):
    answer = site.post("rolls/1/sheet", image="", seen=dict(misspelled=1))
    assert refused(answer) == ["misspelled"]
