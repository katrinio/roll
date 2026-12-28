import hashlib
import html
import mimetypes
import re
from pathlib import Path

from fastapi import HTTPException, Response

from roll.version import get_version


def mount_assets(app, directory=Path(__file__).parent / "static"):
    # Freeze bytes and URLs together for the lifetime of this application instance.
    files = {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }
    version = get_version()
    digest = hashlib.sha256()
    for name, data in files.items():
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    prefix = "/assets/" + digest.hexdigest() + "/"

    def html_page(name):
        page = files.pop(name).decode().replace("{{version}}", html.escape(version))
        return re.sub(
            r'(?:href|src)="/([^"#]+)"',
            lambda m: (
                m[0].replace("/" + m[1], prefix + m[1]) if m[1] in files else m[0]
            ),
            page,
        )

    page = html_page("index.html")
    login = html_page("login.html")  # served by rl serve, see roll.web.auth

    @app.get("/")
    @app.get("/index.html")
    def index():
        return Response(
            page, media_type="text/html", headers={"Cache-Control": "no-cache"}
        )

    @app.get(prefix + "{name:path}")
    def asset(name: str):
        if name not in files:
            raise HTTPException(404)
        media = (
            "application/manifest+json"
            if name.endswith(".webmanifest")
            else mimetypes.guess_type(name)[0]
        )
        return Response(
            files[name],
            media_type=media,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    return login
