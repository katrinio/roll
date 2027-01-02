"""A field that the API does not know is refused, on every route of both modes."""

import re
import unittest

from fastapi.routing import APIRoute

from tests.integration.test_server import ServerCase
from tests.integration.test_web import WebCase


class LocalInputTests(WebCase):
    only_here = "/api/preview"

    def test_an_unknown_field_is_refused(self):
        paths = [
            route.path
            for route in self.client.app.routes
            if isinstance(route, APIRoute) and route.body_field
        ]
        self.assertIn(self.only_here, paths)
        for path in paths:
            # The event tells which model of /api/usage is meant.
            event = {"event": "settings_menu_opened"} if path == "/api/usage" else {}
            address = re.sub(r"{\w+}", "1", path).removeprefix("/api/")
            with self.subTest(path):
                self.check(self.post(address, **event, misspelled=1))

    def check(self, answer):
        self.assertEqual(answer.status_code, 422)
        # The required fields are missing too, so the status alone says nothing.
        refused = [e for e in answer.json()["detail"] if e["type"] == "extra_forbidden"]
        self.assertEqual([error["loc"][-1] for error in refused], ["misspelled"])


class ServerInputTests(ServerCase):
    only_here = "/api/usage"
    test_an_unknown_field_is_refused = LocalInputTests.test_an_unknown_field_is_refused
    check = LocalInputTests.check

    def test_an_unknown_field_inside_another_is_refused(self):
        self.check(self.post("rolls/1/sheet", image="", seen=dict(misspelled=1)))


if __name__ == "__main__":
    unittest.main()
