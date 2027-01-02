"""An isolated rl serve for docs/smoke-test.md: python -m tests.smoke_server [PORT]

Everything is temporary and is deleted when the server stops: HOME (see tests/__init__.py),
the catalog and the sample scans. It listens on this computer only."""

import sys
import tempfile
from pathlib import Path

import httpx
import uvicorn
from PIL import Image, ImageDraw

from roll.version import get_version
from roll.web import auth, logs
from roll.web.server import create_app, prepare
from tests.support import server_settings, sign_in


def frame(path: Path, number: int) -> None:
    """A landscape that differs from frame to frame."""
    image = Image.new("RGB", (1200, 800), (90 + number * 9, 130, 200 - number * 7))
    draw = ImageDraw.Draw(image)
    left = 80 * number % 1000
    draw.ellipse((left, 120, left + 130, 250), fill=(250, 230, 170))
    for layer in range(3):
        peak = 300 + layer * 150 + number * 37 % 90
        points = [(0, 800), (0, peak + 90), (left + 200, peak), (1200, peak + 120)]
        shade = 110 - layer * 35
        draw.polygon([*points, (1200, 800)], fill=(shade, shade + 20, shade))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, quality=88)


def main(port: int) -> None:
    with tempfile.TemporaryDirectory(prefix="roll-smoke-") as tmp:
        base = Path(tmp).resolve()
        for folder, count in (("lab-scans", 12), ("old-scans-2019", 8)):
            for number in range(1, count + 1):
                frame(base / "scans" / folder / f"{number:02}.jpg", number)
        data = base / "data"
        data.mkdir()
        url = f"http://127.0.0.1:{port}"
        settings = server_settings(public_url=url)
        prepare(data, settings)
        with httpx.Client() as client:
            user = sign_in(data, client, settings, sub="smoke-test")
        app = create_app(data, port, settings)

        # The test account has no Telegram, so this address, and only here, signs it in.
        @app.middleware("http")
        async def start(request, call_next):
            if request.url.path != "/start":
                return await call_next(request)
            answer = auth.RedirectResponse("/", 303)
            session = auth.start_session(data, user.id)  # works again after a sign-out
            answer.set_cookie(
                settings.session_cookie, session, httponly=True, samesite="lax"
            )
            return answer

        logs.setup()
        print(f"Roll {get_version()}\nOpen  {url}/start\nScans {base / 'scans'}", flush=True)  # fmt: skip
        uvicorn.run(
            logs.RequestLog(app), host="127.0.0.1", port=port, log_config=None, access_log=False
        )  # fmt: skip


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 8790)
