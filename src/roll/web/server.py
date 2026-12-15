import base64
from dataclasses import asdict
import io
import secrets
import sqlite3
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from contextlib import closing
from threading import Lock
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from roll.web.assets import mount_assets
from pydantic import BaseModel, ConfigDict, Field

from roll.app.archive import server_catalog, sheets
from roll.app.archive.web_rolls import (
    describe,
    edit_roll,
    edit_tags,
    import_roll,
    plan_import,
    refresh_sheet,
    sheet_path,
)
from roll.app.workspace import db, dictionaries, films, rolls, scans, stock
from roll.app.workspace.db import transaction
from roll.app.workspace.lock import ArchiveBusy


# A base64 contact sheet at the size limit plus room for the other fields.
MAX_BODY = server_catalog.MAX_SHEET_BYTES * 4 // 3 + 2**16


def text(default=...):
    return Field(default, max_length=512)


class Tag(BaseModel):
    value: str = Field(min_length=1, max_length=512)
    remove: bool = False


class Source(BaseModel):
    path: str = Field(max_length=4096)


class FilmChoice(BaseModel):
    """film is an existing label, or the name of a new film with its ISO and format."""

    film: str = text()
    film_iso: int | str | None = None  # checked by films.check
    film_format: str | None = text(None)


def picked(conn, body: FilmChoice):
    return films.pick(conn, body.film, body.film_iso, body.film_format)


class NewStock(FilmChoice):
    quantity: int
    comment: str = text("")


class StockEdit(BaseModel):
    restock: int | None = None
    quantity: int | None = None
    expected: int | None = None  # the quantity the user saw
    comment: str | None = text(None)


class Load(BaseModel):
    camera: str = text()
    loaded_at: str = text()
    keep_comment: bool = True


class NewCamera(BaseModel):
    name: str = text()


class NewRoll(FilmChoice):
    camera: str = text()
    loaded_at: str = text()
    name: str = text("")
    comment: str = text("")


class RollEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = text(None)
    comment: str = text(None)
    film: str = text(None)
    film_iso: int | str | None = None  # checked by films.check
    film_format: str | None = text(None)
    camera: str = text(None)
    loaded_at: str = text(None)
    original_source: str = text(None)
    digital_copy: str = text(None)
    original_status: str = text(None)
    keywords: list[str] | None = None
    features: list[str] | None = None
    keywords_seen: list[
        str
    ] = []  # what the form showed: only the difference is applied
    features_seen: list[str] = []


class Status(BaseModel):
    status: str = text()


class SheetUpload(BaseModel):
    image: str  # base64 JPEG made in the browser


class NewSheetRoll(SheetUpload, FilmChoice):
    name: str = text()
    loaded_at: str = text()
    camera: str = text()
    tags: str = ""


class Confirm(FilmChoice):
    ticket: str
    name: str
    loaded_at: str
    camera: str
    tags: str = ""


def pick_folder():
    if sys.platform == "darwin":
        command = ["osascript", "-e", "POSIX path of (choose folder)"]
    else:
        command = ["zenity", "--file-selection", "--directory"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Folder picker unavailable. Enter the path below.") from None
    if result.returncode:
        raise ValueError("No folder selected. Try again or enter its path.")
    return result.stdout.rstrip("\n")


def create_app(root: Path, port: int, public_url: str | None = None):
    """public_url turns on the server mode of rl serve: no access to server paths."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    remote = public_url is not None
    if remote:
        url = urlsplit(public_url)
        host, origin = url.netloc, f"{url.scheme}://{url.netloc}"
    else:
        host = f"127.0.0.1:{port}"
        origin = f"http://{host}"
    lock = Lock()
    pending = {}

    def connect():
        return closing(db.connect(root))

    def shelf(conn):
        return dict(
            stock=[asdict(item) for item in stock.items(conn)],
            films=films.items(conn),
            formats=films.FORMATS,
            cameras=dictionaries.values(conn, "cameras"),
        )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        headers = request.headers
        if headers.get("host") != host or headers.get("sec-fetch-site", "none") not in (
            "none",
            "same-origin",
        ):
            return JSONResponse({"detail": "Local requests only."}, 403)
        if request.method != "GET" and (
            headers.get("origin") != origin or headers.get("x-roll") != "1"
        ):
            return JSONResponse({"detail": "Invalid request origin."}, 403)
        # Refused before the body is read; nginx enforces a matching limit in front.
        size = headers.get("content-length", "")
        if request.method != "GET" and not (size.isdecimal() and int(size) <= MAX_BODY):
            return JSONResponse({"detail": "Request body missing or too large."}, 413)
        try:
            response = await call_next(request)
        except (ArchiveBusy, stock.StockGone, stock.StockChanged) as exc:
            # Stock conflicts: the page reloads the shelf and asks again.
            return JSONResponse({"detail": str(exc)}, 409)
        except LookupError:
            return JSONResponse({"detail": "Roll not found."}, 404)
        except (OSError, ValueError, sqlite3.Error) as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def view(roll):
        if remote:  # never reads scans_dir: the server has no scans
            return describe(
                root, roll, server_catalog.sheet_file(root, roll.id).is_file()
            )
        return describe(root, roll)

    def sheet_image(roll):
        if remote:
            image = server_catalog.sheet_file(root, roll.id)
            return image if image.is_file() else None
        return sheet_path(root, roll)

    @app.get("/health")
    def health():
        with connect() as conn:
            conn.execute("SELECT 1")
        return dict(status="ok")

    @app.get("/api/rolls")
    def archive():
        with connect() as conn:
            items = [view(roll) for roll in rolls.list_all(conn)]
        return dict(
            rolls=items, warnings=[], root=None if remote else str(root), remote=remote
        )

    @app.get("/api/sheet/{roll_id}")
    def sheet(roll_id: str):
        with connect() as conn:
            image = sheet_image(rolls.get(conn, roll_id))
        if image is None:
            raise HTTPException(404, "No sheet available.")
        return FileResponse(image, media_type="image/jpeg")

    @app.post("/api/tags/{roll_id}")
    def tags(roll_id: str, tag: Tag):
        with connect() as conn:
            return view(edit_tags(conn, roll_id, tag.value, tag.remove))

    @app.post("/api/rolls")
    def new_roll(body: NewRoll):
        with connect() as conn:
            values = body.model_dump(exclude={"film_iso", "film_format"})
            return view(rolls.create(conn, **{**values, "film": picked(conn, body)}))

    @app.post("/api/rolls/{roll_id}")
    def change_roll(roll_id: str, body: RollEdit):
        with connect() as conn:
            changes = body.model_dump(exclude_unset=True)
            iso, format = (
                changes.pop("film_iso", None),
                changes.pop("film_format", None),
            )
            if "film" in changes:
                changes["film"] = films.pick(conn, changes["film"], iso, format)
            return view(edit_roll(conn, root, roll_id, changes, refresh=not remote))

    @app.post("/api/rolls/{roll_id}/status")
    def change_status(roll_id: str, body: Status):
        with connect() as conn:
            roll = rolls.set_status(conn, roll_id, body.status)
        if not remote:
            refresh_sheet(root, roll)
        return view(roll)

    @app.get("/api/stock")
    def shelf_view():
        with connect() as conn:
            return shelf(conn)

    @app.post("/api/stock")
    def add_stock(body: NewStock):
        with connect() as conn:
            stock.add(conn, picked(conn, body), body.quantity, body.comment)
            return shelf(conn)

    @app.post("/api/cameras")
    def add_camera(body: NewCamera):
        with connect() as conn:
            with transaction(conn):
                dictionaries.ensure(conn, "cameras", body.name)
            return shelf(conn)

    @app.post("/api/stock/{item_id}")
    def change_stock(item_id: int, body: StockEdit):
        with connect() as conn:
            with transaction(conn):
                if body.restock is not None:
                    stock.restock(conn, item_id, body.restock)
                if body.quantity is not None:
                    if body.expected is None:
                        raise ValueError("Send the quantity you saw as expected.")
                    stock.set_quantity(conn, item_id, body.quantity, body.expected)
                if "comment" in body.model_fields_set:
                    stock.set_comment(conn, item_id, body.comment)
            return shelf(conn)

    @app.post("/api/stock/{item_id}/load")
    def load(item_id: int, body: Load):
        with connect() as conn:
            roll = rolls.load_from_stock(
                conn,
                item_id,
                camera=body.camera,
                loaded_at=body.loaded_at,
                # None takes the note from the position as it is now, not from the page.
                comment=None if body.keep_comment else "",
            )
            return view(roll)

    if remote:

        @app.post("/api/rolls/{roll_id}/sheet")
        def upload_sheet(roll_id: str, body: SheetUpload):
            data = base64.b64decode(body.image, validate=True)
            with connect() as conn:
                return view(
                    server_catalog.store(
                        conn, root, data, lambda c: server_catalog.processed(c, roll_id)
                    )
                )

        @app.post("/api/import")
        def import_sheet(body: NewSheetRoll):
            data = base64.b64decode(body.image, validate=True)
            fields = body.model_dump(include={"name", "loaded_at", "camera"})
            tags = [tag for tag in body.tags.split(",") if tag.strip()]
            with connect() as conn:
                fields["film"] = picked(conn, body)
                return view(
                    server_catalog.store(
                        conn,
                        root,
                        data,
                        lambda c: rolls.create(
                            c, status="processed", keywords=tags, **fields
                        ),
                    )
                )

        mount_assets(app)
        return app

    @app.post("/api/rolls/{roll_id}/scans")
    def add_scans(roll_id: str, source: Source):
        with connect() as conn:
            scans.attach(conn, root, roll_id, Path(source.path.strip()))
            roll = rolls.get(conn, roll_id)
        refresh_sheet(root, roll)
        return view(roll)

    @app.post("/api/rolls/{roll_id}/sheet")
    def build_sheet(roll_id: str):
        with connect() as conn:
            roll = rolls.get(conn, roll_id)
        if not refresh_sheet(root, roll):
            raise ValueError("Unable to build the contact sheet. Check the scans.")
        return view(roll)

    @app.post("/api/pick")
    def pick():
        return pick_folder()

    @app.post("/api/preview")
    def preview(source: Source):
        with connect() as conn:
            plan = plan_import(conn, root, source.path)
        skipped = []
        state = sheets.Snapshot("", tuple(p for p, _ in plan.files), b"", None)
        preview = sheets.render(
            state,
            sheets.Settings(width=210, height=140),
            lambda p, e: skipped.append(p.name),
        )
        if not preview:
            raise ValueError(
                "No readable images found. Check the scans and permissions."
            )
        data = io.BytesIO()
        preview[0].save(data, "JPEG", quality=88)
        ticket = secrets.token_urlsafe()
        with lock:
            pending.clear()
            pending[ticket] = plan
        return dict(
            ticket=ticket,
            count=len(plan.files),
            skipped=skipped,
            in_place=plan.in_place,
            image=base64.b64encode(data.getvalue()).decode(),
            # roll.toml next to the scans is not read: the database is the only source.
            name=plan.folder.name,
            existing=[],
            film="",
            camera="",
            loaded_at="",
            keywords=[],
        )

    @app.post("/api/import")
    def confirm(body: Confirm):
        with lock, connect() as conn:
            plan = pending.get(body.ticket)
            if not plan or plan_import(conn, root, str(plan.folder)) != plan:
                raise ValueError("Folder or preview changed. Preview again.")
            roll = import_roll(
                conn, root, plan, body.model_dump(), body.tags.split(",")
            )
            pending.clear()
        # The import is committed. A failed sheet shows up as missing, not as an error inviting a retry.
        refresh_sheet(root, roll)
        return view(roll)

    mount_assets(app)
    return app


def serve(root: Path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(root, port)
        url = f"http://127.0.0.1:{port}/"
        print(url, flush=True)
        sock.listen()
        webbrowser.open(url)
        uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False)).run(
            sockets=[sock]
        )


def serve_remote(root: Path, port: int, public_url: str):
    url = urlsplit(public_url)
    if url.scheme not in ("http", "https") or not url.netloc or url.path.strip("/"):
        raise ValueError("Give the public URL as https://host, without a path.")
    if not db.db_path(root).is_file():
        raise ValueError(
            f"No archive database at {db.db_path(root)}. "
            "Copy a catalog made by rl publish there, or run rl init for an empty one."
        )
    with closing(db.connect(root)) as conn:
        server_catalog.recover(conn, root)
    print(f"Serving {root} as {public_url} on port {port}", flush=True)
    uvicorn.run(
        create_app(root, port, public_url),
        host="0.0.0.0",
        port=port,
        proxy_headers=False,
    )
