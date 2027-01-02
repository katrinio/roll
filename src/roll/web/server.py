import base64
from dataclasses import asdict
import io
import logging
import secrets
import sqlite3
import socket
import subprocess
import sys
import webbrowser
from pathlib import Path
from contextlib import asynccontextmanager, closing
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from roll.web.assets import mount_assets
from pydantic import BaseModel, ConfigDict, Field

from roll.web.web_rolls import (
    add_sheet,
    describe,
    edit_roll,
    edit_tags,
    import_roll,
    plan_import,
    refresh_sheet,
    sheet_path,
)
from roll.app.workspace import (
    accounts,
    db,
    dictionaries,
    equipment,
    films,
    rolls,
    scans,
    server_catalog,
    sheets,
    stock,
)
from roll.app.workspace.db import transaction
from roll.app.workspace.lock import ArchiveBusy
from roll.app.workspace.statuses import allowed
from roll.messages import set_language


log = logging.getLogger(__name__)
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
    film_iso: int | str | None = None  # a value or a range, checked by films.check
    film_format: str | None = text(None)


def picked(conn, body: FilmChoice):
    return films.pick(conn, body.film, body.film_iso, body.film_format)


class Exposed(BaseModel):
    exposure_index: int | str | None = None  # checked by rolls.create and rolls.update


class Creation(Exposed):
    """Creates a roll. The page sends the same request_id when it repeats the request."""

    request_id: UUID | None = None


class NewStock(FilmChoice):
    quantity: int
    comment: str = text("")


class StockEdit(BaseModel):
    restock: int | None = None
    quantity: int | None = None
    expected: int | None = None  # the quantity the user saw
    comment: str | None = text(None)


class FilmCorrection(Exposed):
    model_config = ConfigDict(extra="forbid")
    previous: str
    film: str | None = text(None)
    film_iso: int | str | None = None
    film_format: str | None = text(None)
    name: str | None = text(None)
    quantity: int | None = None
    comment: str | None = text(None)
    stock_id: int | None = None
    roll_id: str | None = None
    expected: int | None = None
    everywhere: tuple[int, int] | None = None
    merge: str | None = None  # the saved film the user agreed to join


class DeleteStock(BaseModel):
    expected: int
    quantity: int


class DeleteRoll(BaseModel):
    revision: str


class Load(Creation):
    camera: str = text()
    loaded_at: str = text()
    keep_comment: bool = True
    lenses: list[str] = []


class NewCamera(BaseModel):
    name: str = text()
    interchangeable: bool | None = None  # left out: the lens type stays as it is
    mount: str = text("")
    with_camera: str = text("")  # takes the same lenses as this camera
    new: bool = False  # the add form: an existing camera is refused, not changed


class LensForm(BaseModel):
    name: str = text()
    focal: str = text("")
    aperture: str = text("")
    mount: str = text("")
    with_camera: str = text("")  # fits this camera, so no mount name is needed
    macro: bool = False  # a checked box sends "on", an unchecked one nothing
    comment: str = text("")


class NewAdapter(BaseModel):
    lens_mount: str = text()
    camera_mount: str = text()
    name: str = text("")


class DeleteEquipment(BaseModel):
    kind: Literal["cameras", "lenses", "adapters"]
    name: str = text()


class NewRoll(FilmChoice, Creation):
    camera: str = text()
    loaded_at: str = text()
    name: str = text("")
    comment: str = text("")
    lenses: list[str] = []


class RollEdit(Exposed):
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
    lenses: list[str] | None = None  # replaces the roll's lenses
    keywords_seen: list[
        str
    ] = []  # what the form showed: only the difference is applied
    features_seen: list[str] = []


class Failure(BaseModel):
    failed_comment: str = text("")


class Status(Failure):
    status: str = text()
    expected: str = text()  # the status the user saw


class SheetUpload(BaseModel):
    image: str  # base64 JPEG made in the browser


class Seen(BaseModel):
    """What the page showed of a roll: its status and the title of the sheet."""

    status: str
    loaded_at: str
    film: str  # with ISO and format it may be longer than text() allows
    camera: str


class RollSheet(SheetUpload):
    seen: Seen | None = None


class SheetImport(SheetUpload, Creation):
    name: str = text("")
    loaded_at: str = text()
    camera: str = text()
    tags: str = ""
    lenses: list[str] = []


class NewSheetRoll(SheetImport, FilmChoice):
    pass


class StockSheetRoll(SheetImport):
    keep_comment: bool = True


class Consent(BaseModel):
    allow: bool


# What only the browser knows. Fixed words: a search text or a file name does not fit in.
class SheetPrepared(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["sheet_prepared"]
    outcome: Literal["ready", "no_files", "unreadable", "too_large"]
    format: Literal["jpeg", "tiff", "mixed"] | None = None


class SaveFailed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["save_failed"]
    operation: Literal["stock", "manual", "import", "attach"]
    reason: Literal["validation", "conflict", "server", "browser", "network"]


class SectionOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["section_opened"]
    section: Literal[
        "fridge", "equipment", "camera", "lens", "roll", "new", "import", "load"
    ]


class ArchiveSearched(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["archive_searched"]
    tool: Literal["search", "filter", "group"]
    field: Literal["loaded_at", "film", "camera", "lenses", "keywords"] | None = None
    found: bool


class SettingsMenuOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["settings_menu_opened"]


class Confirm(FilmChoice, Exposed):
    ticket: str
    name: str
    loaded_at: str
    camera: str
    tags: str = ""
    lenses: list[str] = []


def pick_folder():
    if sys.platform == "darwin":
        command = ["osascript", "-e", "POSIX path of (choose folder)"]
    else:
        command = ["zenity", "--file-selection", "--directory"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except OSError, subprocess.TimeoutExpired:
        raise ValueError("Folder picker unavailable. Use Enter folder path.") from None
    if result.returncode:
        raise ValueError("No folder selected. Try again or enter its path.")
    return result.stdout.rstrip("\n")


def create_app(root: Path, port: int, settings=None):
    """settings (roll.web.auth.Settings) turn on the server mode of rl serve.

    root is then the data folder with auth.db and a catalog per user, and server paths are out of reach."""
    remote = settings is not None
    if remote:
        from roll.web import auth
        from roll.web.analytics import Analytics

        analytics = Analytics(settings)

        url = urlsplit(settings.public_url)
        host, origin = url.netloc, f"{url.scheme}://{url.netloc}"
    else:
        host = f"127.0.0.1:{port}"
        origin = f"http://{host}"

    @asynccontextmanager
    async def lifespan(_):
        yield
        if remote:  # not atexit: uvicorn ends the process with the signal it got
            await run_in_threadpool(analytics.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    lock = Lock()
    pending = {}

    def archive_root(request: Request) -> Path:
        return request.state.root if remote else root

    Root = Annotated[Path, Depends(archive_root)]

    def connect(root):
        return closing(db.connect(root))

    def track(request: Request, event: str, **properties):
        """Report what a route has saved; rl web reports nothing."""
        if remote:
            analytics.track(request.state.user, event, **properties)

    def roll_facts(conn, body):
        # Read before the roll is saved: a failure here must not follow a commit.
        if not remote:
            return {}
        return dict(
            new_camera=dictionaries.find(conn, "cameras", body.camera) is None,
            lenses_count=len(body.lenses),
            rolls_total=len(rolls.list_all(conn)) + 1,
        )

    def new_id(conn, request, body):
        # The address tells a film of the Fridge from a new one.
        content = body.model_dump_json(exclude={"request_id"})
        return rolls.new_id(
            conn, body.request_id, f"{request.url.path}\n{content}".encode()
        )

    def position(item):
        status, origin = ("failed", "available") if item.failed else ("available", None)
        return asdict(item) | dict(
            status=status, failed_from=origin, next=allowed(status, origin)
        )

    def moved(request, steps, trigger):
        for old, new in steps:
            track(
                request,
                "roll_lifecycle_transition",
                from_status=old,
                to_status=new,
                trigger=trigger,
            )

    def shelf(conn):
        return dict(
            stock=[position(item) for item in stock.items(conn)],
            films=films.items(conn),
            formats=films.FORMATS,
            cameras=dictionaries.values(conn, "cameras"),
            equipment=gear(conn),
        )

    def gear(conn):
        cameras = equipment.cameras(conn)
        fit = {
            camera["name"]: equipment.fits(conn, camera["name"]) for camera in cameras
        }
        return dict(
            cameras=cameras,
            lenses=[
                lens
                | dict(
                    fits=[
                        dict(camera=camera, via=found[lens["label"]])
                        for camera, found in fit.items()
                        if lens["label"] in found
                    ]
                )
                for lens in equipment.lenses(conn)
            ],
            adapters=equipment.adapters(conn),
            mounts=dictionaries.values(conn, "mounts"),
        )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        headers, path = request.headers, request.url.path
        navigation = (
            remote
            and request.method == "GET"
            and headers.get("sec-fetch-mode") == "navigate"
            and auth.navigable(path)
        )
        if headers.get("host") != host or (
            not navigation
            and headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
        ):
            return JSONResponse({"detail": "Local requests only."}, 403)
        # The sign-out form cannot add a header; its origin is still checked.
        # The admin API is called with a bearer token, not a cookie.
        if (
            request.method != "GET"
            and (
                headers.get("origin") != origin
                or (headers.get("x-roll") != "1" and not (remote and path == "/logout"))
            )
            and not (remote and path.startswith("/admin-api/"))
        ):
            return JSONResponse({"detail": "Invalid request origin."}, 403)
        # Refused before the body is read; nginx enforces a matching limit in front.
        size = headers.get("content-length", "")
        if request.method != "GET" and not (size.isdecimal() and int(size) <= MAX_BODY):
            return JSONResponse({"detail": "Request body missing or too large."}, 413)
        if remote and not auth.public(path):
            token = auth.read_cookie(request, settings.session_cookie)
            user = await run_in_threadpool(auth.session_user, root, token)
            if user is None:
                if path == "/":
                    return RedirectResponse("/login", 303)
                return JSONResponse({"detail": "Sign in again."}, 401)
            request.state.user = user
            request.state.root = await run_in_threadpool(
                accounts.archive, root, user, auth.is_owner(settings, user)
            )
            # The answer to the consent question is not a visit: it may be a refusal.
            if path.startswith("/api/") and path != "/api/analytics":
                analytics.visit(user)
        # reason is a fixed code for save_failed: the text of an error may hold user data.
        try:
            response = await call_next(request)
        except rolls.Repeated as again:  # saved and reported the first time
            return JSONResponse(view(archive_root(request), again.roll))
        except rolls.RequestReused as exc:
            return JSONResponse(
                {"detail": str(exc), "reason": "conflict", "saved": exc.roll.id}, 409
            )
        except rolls.FilmSaved as exc:
            return JSONResponse(
                {"detail": str(exc), "reason": "conflict", "merge": exc.film}, 409
            )
        except (
            ArchiveBusy,
            stock.StockGone,
            stock.StockChanged,
            rolls.StatusChanged,
        ) as exc:
            # The page shows the shelf or the roll as it is now and asks again.
            return JSONResponse({"detail": str(exc), "reason": "conflict"}, 409)
        except LookupError:
            return JSONResponse(
                {"detail": "Roll not found.", "reason": "conflict"}, 404
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc), "reason": "validation"}, 400)
        except (OSError, sqlite3.Error) as exc:
            detail = str(exc)
            if remote:  # the text may name a path of the server and the user's id
                log.error("Request failed", exc_info=exc)
                detail = "The server could not do this. Try again."
            return JSONResponse({"detail": detail, "reason": "server"}, 400)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def view(root, roll):
        if remote:  # never reads scans_dir: the server has no scans
            return describe(
                root, roll, server_catalog.sheet_file(root, roll.id).is_file()
            )
        return describe(root, roll)

    def sheet_image(root, roll):
        if remote:
            image = server_catalog.sheet_file(root, roll.id)
            return image if image.is_file() else None
        return sheet_path(root, roll)

    @app.get("/health")
    def health():
        with closing(accounts.connect(root)) if remote else connect(root) as conn:
            conn.execute("SELECT 1")
        return dict(status="ok")

    @app.get("/api/rolls")
    def archive(request: Request, root: Root):
        with connect(root) as conn:
            items = [view(root, roll) for roll in rolls.list_all(conn)]
        return dict(
            rolls=items,
            warnings=[],
            root=None if remote else str(root),
            remote=remote,
            analytics=analytics.state(request.state.user) if remote else None,
        )

    @app.get("/api/sheet/{roll_id}")
    def sheet(roll_id: str, root: Root):
        with connect(root) as conn:
            image = sheet_image(root, rolls.get(conn, roll_id))
        if image is None:
            raise HTTPException(404, "No sheet available.")
        return FileResponse(image, media_type="image/jpeg")

    @app.post("/api/tags/{roll_id}")
    def tags(roll_id: str, tag: Tag, request: Request, root: Root):
        with connect(root) as conn:
            roll = edit_tags(conn, roll_id, tag.value, tag.remove)
        track(request, "roll_edited", fields=["keywords"], place="tags")
        return view(root, roll)

    @app.post("/api/rolls")
    def new_roll(body: NewRoll, request: Request, root: Root):
        with connect(root) as conn:
            values = body.model_dump(exclude={"film_iso", "film_format", "request_id"})
            facts = roll_facts(conn, body)
            with transaction(conn):
                roll = rolls.create(
                    conn,
                    roll_id=new_id(conn, request, body),
                    **{**values, "film": picked(conn, body)},
                )
        track(request, "roll_created", method="manual", source="new", **facts)
        return view(root, roll)

    @app.post("/api/rolls/{roll_id}")
    def change_roll(roll_id: str, body: RollEdit, request: Request, root: Root):
        with connect(root) as conn:
            changes = body.model_dump(exclude_unset=True)
            iso, format = (
                changes.pop("film_iso", None),
                changes.pop("film_format", None),
            )
            if "film" in changes:
                changes["film"] = films.pick(conn, changes["film"], iso, format)
            fields = sorted(name for name in changes if not name.endswith("_seen"))
            roll = edit_roll(conn, root, roll_id, changes, refresh=not remote)
        if fields:
            track(request, "roll_edited", fields=fields, place="form")
        return view(root, roll)

    @app.post("/api/films/edit")
    def correct_film(body: FilmCorrection, request: Request, root: Root):
        if (body.stock_id is None) == (body.roll_id is None):
            raise ValueError("Choose a stock position or a roll.")
        own = {"quantity"} if body.stock_id is not None else {"name", "exposure_index"}
        fields = {"comment", *own}
        changes = body.model_dump(include=fields, exclude_unset=True, exclude_none=True)
        details = (
            (body.film, body.film_iso, body.film_format)
            if body.film is not None
            else None
        )
        with connect(root) as conn:
            changed = rolls.correct_film(
                conn,
                body.previous,
                details,
                stock_id=body.stock_id,
                roll_id=body.roll_id,
                expected=body.expected,
                everywhere=body.everywhere,
                merge=body.merge,
                changes=changes,
            )
        if not remote:
            for roll in changed:
                refresh_sheet(root, roll)
        edited = sorted([*changes, *(["film"] if details else [])])
        if edited and body.stock_id is not None:
            track(request, "stock_edited", fields=edited)
        elif edited:
            track(request, "roll_edited", fields=edited, place="fridge")
        return {"saved": True}

    @app.post("/api/rolls/{roll_id}/delete")
    def delete_roll(roll_id: str, body: DeleteRoll, root: Root):
        with connect(root) as conn:
            deletion = (
                server_catalog.deleting(conn, root, roll_id)
                if remote
                else transaction(conn)
            )
            with deletion:
                roll = rolls.get(conn, roll_id)
                if view(root, roll)["revision"] != body.revision:
                    raise rolls.StatusChanged(
                        "The roll changed. Check it before deleting."
                    )
                rolls.delete(conn, roll_id)
        return {"deleted": True}

    @app.post("/api/rolls/{roll_id}/status")
    def change_status(roll_id: str, body: Status, request: Request, root: Root):
        with connect(root) as conn:
            roll = rolls.set_status(
                conn,
                roll_id,
                body.status,
                expected=body.expected,
                failed_comment=body.failed_comment,
            )
        moved(request, [(body.expected, roll.status)], "button")
        if not remote:
            refresh_sheet(root, roll)
        return view(root, roll)

    @app.get("/api/stock")
    def shelf_view(root: Root):
        with connect(root) as conn:
            return shelf(conn)

    @app.post("/api/stock")
    def add_stock(body: NewStock, request: Request, root: Root):
        with connect(root) as conn:
            stock.add(conn, picked(conn, body), body.quantity, body.comment)
            track(request, "film_stocked", quantity=body.quantity, method="form")
            return shelf(conn)

    @app.post("/api/cameras")
    def add_camera(body: NewCamera, request: Request, root: Root):
        with connect(root) as conn:
            equipment.save_camera(conn, **body.model_dump())
            event = "equipment_added" if body.new else "equipment_edited"
            track(request, event, kind="camera")
            return shelf(conn)

    @app.post("/api/lenses")
    def add_lens(body: LensForm, request: Request, root: Root):
        with connect(root) as conn:
            # One transaction: a refused duplicate leaves the camera as it was.
            with transaction(conn):
                mount = (
                    equipment.camera_mount(conn, body.with_camera)
                    if body.with_camera
                    else body.mount
                )
                equipment.ensure_lens(
                    conn,
                    body.name,
                    body.focal,
                    body.aperture,
                    mount,
                    macro=body.macro,
                    comment=body.comment,
                    new=True,
                )
            track(request, "equipment_added", kind="lens")
            return shelf(conn)

    @app.post("/api/lenses/{lens_id}")
    def edit_lens(lens_id: int, body: LensForm, request: Request, root: Root):
        with connect(root) as conn:
            equipment.update_lens(
                conn,
                lens_id,
                body.name,
                body.focal,
                body.aperture,
                body.mount,
                with_camera=body.with_camera,
                macro=body.macro,
                comment=body.comment,
            )
            track(request, "equipment_edited", kind="lens")
            return shelf(conn)

    @app.post("/api/adapters")
    def add_adapter(body: NewAdapter, request: Request, root: Root):
        with connect(root) as conn:
            equipment.ensure_adapter(
                conn, body.lens_mount, body.camera_mount, body.name, new=True
            )
            track(request, "equipment_added", kind="adapter")
            return shelf(conn)

    @app.post("/api/equipment/delete")
    def delete_equipment(body: DeleteEquipment, root: Root):
        with connect(root) as conn:
            equipment.delete(conn, body.kind, body.name)
            return shelf(conn)

    @app.post("/api/stock/{item_id}")
    def change_stock(item_id: int, body: StockEdit, request: Request, root: Root):
        with connect(root) as conn:
            with transaction(conn):
                if body.restock is not None:
                    stock.restock(conn, item_id, body.restock)
                if body.quantity is not None:
                    if body.expected is None:
                        raise ValueError("Send the quantity you saw as expected.")
                    stock.set_quantity(conn, item_id, body.quantity, body.expected)
                if "comment" in body.model_fields_set:
                    stock.set_comment(conn, item_id, body.comment)
            if body.restock is not None:
                track(request, "film_stocked", quantity=body.restock, method="plus_one")
            fields = sorted(body.model_fields_set & {"quantity", "comment"})
            if fields:
                track(request, "stock_edited", fields=fields)
            return shelf(conn)

    @app.post("/api/stock/{item_id}/delete")
    def delete_stock(item_id: int, body: DeleteStock, root: Root):
        with connect(root) as conn:
            stock.delete(conn, item_id, body.quantity, body.expected)
            return shelf(conn)

    @app.post("/api/stock/{item_id}/fail")
    def fail_stock(item_id: int, body: Failure, request: Request, root: Root):
        with connect(root) as conn:
            stock.fail(conn, item_id, body.failed_comment)
            moved(request, [("available", "failed")], "button")
            return shelf(conn)

    @app.post("/api/stock/{item_id}/restore")
    def restore_stock(item_id: int, request: Request, root: Root):
        with connect(root) as conn:
            stock.restore(conn, item_id)
            moved(request, [("failed", "available")], "button")
            return shelf(conn)

    @app.post("/api/stock/{item_id}/load")
    def load(item_id: int, body: Load, request: Request, root: Root):
        with connect(root) as conn:
            facts = roll_facts(conn, body)
            with transaction(conn):
                roll = rolls.load_from_stock(
                    conn,
                    item_id,
                    roll_id=new_id(conn, request, body),
                    camera=body.camera,
                    loaded_at=body.loaded_at,
                    # None takes the note from the position as it is now, not from the page.
                    comment=None if body.keep_comment else "",
                    lenses=body.lenses,
                    exposure_index=body.exposure_index,
                )
        track(request, "roll_created", method="stock", source="fridge", **facts)
        return view(root, roll)

    if remote:
        data_root = root

        @app.post("/api/analytics")
        def analytics_consent(body: Consent, request: Request, root: Root):
            user = request.state.user
            if not analytics.offered(user):
                raise HTTPException(404, "Analytics is off.")
            with connect(root) as conn:
                total = len(rolls.list_all(conn))
                used = total or any(
                    items(conn)
                    for items in (
                        stock.items,
                        equipment.cameras,
                        equipment.lenses,
                        equipment.adapters,
                    )
                )
            with closing(accounts.connect(data_root)) as conn:
                user, first = accounts.set_analytics_consent(conn, user.id, body.allow)
            if first:
                # Dated now. What came before stays unknown: in_use says there was something.
                analytics.track(
                    user,
                    "analytics_started",
                    catalog="in_use" if used else "empty",
                    rolls_total=total,
                )
            analytics.visit(user)
            return dict(analytics=analytics.state(user))

        @app.post("/api/usage")
        def usage(
            body: Annotated[
                SheetPrepared
                | SaveFailed
                | SectionOpened
                | ArchiveSearched
                | SettingsMenuOpened,
                Field(discriminator="event"),
            ],
            request: Request,
        ):
            track(request, **body.model_dump(exclude_none=True))
            return {}

        @app.post("/api/rolls/{roll_id}/sheet")
        def upload_sheet(roll_id: str, body: RollSheet, request: Request, root: Root):
            data = base64.b64decode(body.image, validate=True)
            steps = []

            def finish(conn):
                roll = rolls.get(conn, roll_id)
                if body.seen and any(getattr(roll, k) != v for k, v in body.seen):
                    if server_catalog.holds(root, roll_id, data):
                        raise rolls.Repeated(roll)
                    raise rolls.StatusChanged(
                        "This roll changed meanwhile. Check it and save again."
                    )
                roll, passed = rolls.finish(conn, roll_id)
                steps.extend(passed)
                return roll

            with connect(root) as conn:
                rolls.get(conn, roll_id)  # an unknown roll is refused before its file
                replaced = server_catalog.sheet_file(root, roll_id).is_file()
                roll = server_catalog.store(conn, root, data, finish)
            moved(request, steps, "sheet")
            method = "replace" if replaced else "attach"
            track(request, "contact_sheet_saved", method=method)
            log.info("Contact sheet saved", extra={"roll_id": roll.id})
            return view(root, roll)

        def save_import(request, root, body, source, create):
            """create(conn, **values) adds the archived roll in one step with its sheet."""
            data = base64.b64decode(body.image, validate=True)
            fields = body.model_dump(
                include={"name", "loaded_at", "camera", "lenses", "exposure_index"}
            )
            tags = [tag for tag in body.tags.split(",") if tag.strip()]
            with connect(root) as conn:
                facts = roll_facts(conn, body)
                roll = server_catalog.store(
                    conn,
                    root,
                    data,
                    lambda c: create(
                        c,
                        roll_id=new_id(c, request, body),
                        status="archived",
                        keywords=tags,
                        **fields,
                    ),
                )
            track(request, "roll_created", method="import", source=source, **facts)
            track(request, "contact_sheet_saved", method="import")
            log.info("Roll imported", extra={"roll_id": roll.id})
            return view(root, roll)

        @app.post("/api/import")
        def import_sheet(body: NewSheetRoll, request: Request, root: Root):
            def create(conn, **values):
                return rolls.create(conn, film=picked(conn, body), **values)

            return save_import(request, root, body, "new", create)

        @app.post("/api/stock/{item_id}/import")
        def import_from_stock(
            item_id: int, body: StockSheetRoll, request: Request, root: Root
        ):
            def create(conn, **values):
                comment = None if body.keep_comment else ""
                return rolls.load_from_stock(conn, item_id, comment=comment, **values)

            return save_import(request, root, body, "fridge", create)

        from roll.web import admin

        auth.install(app, root, settings, mount_assets(app), analytics)
        admin.install(app, root, settings, analytics)
        return app

    @app.post("/api/rolls/{roll_id}/scans")
    def add_scans(roll_id: str, source: Source):
        with connect(root) as conn:
            scans.attach(conn, root, roll_id, Path(source.path.strip()))
            return add_sheet(conn, root, rolls.get(conn, roll_id))

    @app.post("/api/rolls/{roll_id}/sheet")
    def build_sheet(roll_id: str):
        with connect(root) as conn:
            return add_sheet(conn, root, rolls.get(conn, roll_id))

    @app.post("/api/pick")
    def pick():
        return pick_folder()

    @app.post("/api/scans")
    def count_scans(source: Source):
        folder, files = scans.source_scans(root.resolve(), Path(source.path.strip()))
        return dict(count=len(files), folder=folder.name)

    @app.post("/api/preview")
    def preview(source: Source):
        with connect(root) as conn:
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
        )

    @app.post("/api/import")
    def confirm(body: Confirm):
        with lock, connect(root) as conn:
            plan = pending.get(body.ticket)
            if not plan or plan_import(conn, root, str(plan.folder)) != plan:
                raise ValueError("The folder has changed. Select it again.")
            roll = import_roll(
                conn, root, plan, body.model_dump(), body.tags.split(",")
            )
            pending.clear()
        # The import is committed. A failed sheet shows up as missing, not as an error inviting a retry.
        refresh_sheet(root, roll)
        return view(root, roll)

    mount_assets(app)
    return app


def serve(root: Path):
    set_language("en")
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


def prepare(data: Path, settings) -> None:
    """Startup of rl serve: upgrade every database and finish interrupted work."""
    from roll.web.auth import is_owner

    if not data.is_dir():
        raise ValueError(f"No data folder at {data}.")
    with closing(accounts.create(data)) as conn:
        users = accounts.users(conn)
    for user in users:
        if user.active and is_owner(settings, user):
            accounts.archive(data, user, True)  # finishes an interrupted adoption
        root = data / "users" / user.id
        if db.db_path(root).is_file():
            with closing(db.connect(root)) as conn:
                server_catalog.recover(conn, root)


def serve_remote(root: Path, port: int, public_url: str):
    from roll.web import logs
    from roll.web.auth import Settings

    logs.setup()
    set_language("en")
    try:
        url = urlsplit(public_url)
        if url.scheme not in ("http", "https") or not url.netloc or url.path.strip("/"):
            raise ValueError("Give the public URL as https://host, without a path.")
        settings = Settings.from_env(public_url)
        prepare(root, settings)
    except ValueError as exc:
        log.critical("Server cannot start", extra={"reason": str(exc)})
        raise SystemExit(1) from None
    uvicorn.run(
        logs.RequestLog(create_app(root, port, settings)),
        host="0.0.0.0",
        port=port,
        proxy_headers=False,
        log_config=None,  # its own would replace logs.setup()
        # It writes whole addresses: invitation codes and the OAuth code and state.
        access_log=False,
    )
