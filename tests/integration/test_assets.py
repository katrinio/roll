import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import tests  # noqa: F401 - a temporary HOME, before Roll reads it
from roll.web.assets import mount_assets


class AssetTests(unittest.TestCase):
    def test_deploy_and_rollback_with_same_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text(
                '<script src="/app.js"></script>{{version}}'
            )
            (root / "login.html").write_text("{{message}}")
            (root / "app.js").write_text("old")

            def build():
                app = FastAPI()
                with patch("roll.web.assets.get_version", return_value="1.2.3"):
                    mount_assets(app, root)
                return TestClient(app)

            old = build()
            page = old.get("/")
            url = re.search('src="([^"]+)', page.text)[1]
            self.assertEqual(page.headers["cache-control"], "no-cache")
            self.assertIn("1.2.3", page.text)
            self.assertIn("immutable", old.get(url).headers["cache-control"])
            (root / "app.js").write_text("new")
            new = build()
            new_url = re.search('src="([^"]+)', new.get("/").text)[1]
            self.assertNotEqual(url, new_url)
            self.assertEqual(new.get(url).status_code, 404)
            self.assertEqual(old.get(url).text, "old")
            self.assertEqual(new.get(new_url).text, "new")
            (root / "app.js").write_text("old")
            self.assertEqual(build().get("/").text, page.text)

    def test_packaged_icons_and_links(self):
        from roll.web import assets

        app = FastAPI()
        mount_assets(app)
        client = TestClient(app)
        page = client.get("/").text
        # Behind Basic auth the manifest loads only with the login sent along.
        self.assertRegex(
            page,
            r'<link rel="manifest" href="/assets/[^"]+" crossorigin="use-credentials"',
        )
        for url in re.findall(r'(?:src|href)="(/assets/[^"]+)"', page):
            response = client.get(url)
            self.assertEqual(response.status_code, 200, url)
            if url.endswith("webmanifest"):
                manifest = json.loads(response.content)
                self.assertEqual(manifest["name"], "Roll")
                for icon in manifest["icons"]:
                    self.assertEqual(
                        client.get(
                            url.rsplit("/", 1)[0] + "/" + icon["src"]
                        ).status_code,
                        200,
                    )
        # sheet.js starts tiff.js as a worker from its own folder, which no link names.
        worker = re.search(r'src="(/assets/[^"]+/)sheet.js"', page)[1] + "tiff.js"
        response = client.get(worker)
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])
        self.assertIn(b"tiffThumbnail", response.content)
        root = Path(assets.__file__).parent / "static/icons"
        for theme in ["light", "dark"]:
            with Image.open(root / theme / "favicon-32.png") as image:
                self.assertEqual(image.size, (32, 32))
                self.assertEqual(image.getchannel("A").getextrema(), (0, 255))
        for name, size in [
            ("apple-touch-icon-180.png", 180),
            ("maskable-192.png", 192),
            ("maskable-512.png", 512),
        ]:
            with Image.open(root / "dark" / name) as image:
                self.assertEqual(image.size, (size, size))
