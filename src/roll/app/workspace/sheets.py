"""Contact sheets of rolls that left the camera. No persistent state outside the JPEG."""

import hashlib
import io
import os
import re
import stat
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageCms, ImageDraw, ImageFont, ImageOps

from roll.app.workspace import db, rolls
from roll.filesystem import SHEET_NAME

PREFIX = b"roll:contact-sheet:v1:"
INCOMPLETE = PREFIX + b"incomplete"
BACKGROUND = "#191919"


@dataclass(frozen=True)
class Settings:
    columns: int = 6
    width: int = 480
    height: int = 320
    gap: int = 14
    quality: int = 93


def natural_key(path: Path):
    return [
        int(s) if s.isdecimal() else s for s in re.split(r"(\d+)", str(path).casefold())
    ], str(path)


def stamp(info: os.stat_result):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def raise_error(error):
    # An unreadable directory must never look like an empty roll.
    raise error


def sources(folder: Path, *, recursive=True):
    files = {}
    for root, dirs, names in folder.walk(on_error=raise_error):
        dirs[:] = [
            d for d in dirs if recursive and not d.startswith(".") and d != "__MACOSX"
        ]
        for name in names:
            path = root / name
            if (
                name.startswith((".", "~"))
                or name.casefold() == SHEET_NAME
                or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
            ):
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                files[path] = stamp(info)
    return sorted(
        files.items(), key=lambda item: natural_key(item[0].relative_to(folder))
    )


@dataclass(frozen=True)
class Snapshot:
    title: str
    photos: tuple[Path, ...]
    signature: bytes
    output: tuple | None


def roll_for(folder: Path):
    """The roll linked to folder, read from the archive database."""
    archive = folder.parent.parent
    with closing(db.connect(archive)) as conn:
        return rolls.by_folder(conn, folder.relative_to(archive).as_posix())


def inspect(folder: Path, settings: Settings, lookup=roll_for) -> Snapshot | None:
    roll = lookup(folder)
    if not roll:
        return None
    title = "   /   ".join(
        str(v) for v in (roll.loaded_at, roll.film, roll.camera) if v
    )
    files = sources(folder)
    data = [(str(p.relative_to(folder)), stat) for p, stat in files]
    digest = hashlib.sha256(repr((settings, title, data)).encode()).hexdigest()
    try:
        output = stamp((folder / SHEET_NAME).lstat())
    except FileNotFoundError:
        output = None
    return Snapshot(title, tuple(p for p, _ in files), PREFIX + digest.encode(), output)


def needs_update(folder: Path, state: Snapshot, force: bool) -> bool:
    if state.output is None:
        return bool(state.photos)
    target = folder / SHEET_NAME
    if target.is_file() and not target.is_symlink():
        try:
            with Image.open(target, formats=["JPEG"]) as image:
                marker = image.info.get("comment", b"")
                if marker == INCOMPLETE:
                    return True
                if re.fullmatch(PREFIX + b"[0-9a-f]{64}", marker):
                    return force or marker != state.signature
        except OSError:
            pass
    raise FileExistsError(target)


def is_current(folder: Path, settings: Settings) -> bool:
    """Whether the folder has a complete Roll sheet of exactly the scans it holds now."""
    state = inspect(folder, settings)
    return bool(state and state.photos and not needs_update(folder, state, False))


def finish(conn, roll_id: str, folder: Path | None) -> rolls.Roll | None:
    """The user added scans or asked for the sheet: a complete sheet of exactly the scans in
    the folder archives the roll. None: there is no such sheet, and the status stays."""
    try:
        if folder is None or not is_current(folder, Settings()):
            return None
    except OSError, ValueError:
        return None
    return rolls.finish(conn, roll_id)[0]


def thumbnail(path: Path, size: tuple[int, int]) -> Image.Image:
    with Image.open(path, formats=["JPEG", "PNG", "TIFF"]) as photo:
        photo.draft("RGB", (min(size), min(size)))
        ImageOps.exif_transpose(photo, in_place=True)
        profile = photo.info.get("icc_profile")
        if photo.mode.startswith("I;16"):
            # RGB conversion would clip 16-bit grayscale values above 255.
            gray = photo.convert("I").point(lambda value: value / 257).convert("L")
            gray.thumbnail(size, Image.Resampling.LANCZOS)
            return to_srgb(gray, profile)
        photo.thumbnail(size, Image.Resampling.LANCZOS)
        if photo.has_transparency_data:
            result = Image.new("RGB", photo.size, BACKGROUND)
            rgba = to_srgb(photo.convert("RGBA"), profile, "RGBA")
            result.paste(rgba, mask=rgba.getchannel("A"))
            return result
        return to_srgb(photo, profile)


SRGB = ImageCms.createProfile("sRGB")


def to_srgb(image: Image.Image, profile: bytes | None, mode="RGB") -> Image.Image:
    """The thumbnail in sRGB, converted from the scan's ICC profile when it has one."""
    if profile:
        try:
            converted = ImageCms.profileToProfile(
                image, io.BytesIO(profile), SRGB, outputMode=mode
            )
            assert converted is not None  # None only when it converts in place
            return converted
        except ImageCms.PyCMSError, OSError, ValueError:
            pass  # an unreadable or mismatched profile: the pixels stay as they are
    return image.convert(mode)


def font(size):
    for name in ("DejaVuSans.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def layout(count: int, title: str, cfg: Settings):
    rows = (count + cfg.columns - 1) // cfg.columns
    top = cfg.gap + (66 if title else 0)
    stride = cfg.height + 36 + cfg.gap
    return (
        (cfg.columns * (cfg.width + cfg.gap) + cfg.gap, top + rows * stride),
        top,
        stride,
    )


def render(state: Snapshot, cfg: Settings, warn) -> tuple[Image.Image, bytes] | None:
    size, top, stride = layout(len(state.photos), state.title, cfg)
    sheet = Image.new("RGB", size, BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    label = font(21)
    if state.title:
        draw.text((cfg.gap, cfg.gap), state.title, "#eeeeee", font(36))
    count = 0
    for path in state.photos:
        try:
            photo = thumbnail(path, (cfg.width, cfg.height))
        except Exception as error:
            # Individual Pillow decoders raise different exceptions for bad scans.
            warn(path, error)
            continue
        row, column = divmod(count, cfg.columns)
        x = cfg.gap + column * (cfg.width + cfg.gap)
        y = top + row * stride
        sheet.paste(
            photo,
            (x + (cfg.width - photo.width) // 2, y + (cfg.height - photo.height) // 2),
        )
        name = " ".join(path.name.splitlines())
        while len(name) > 4 and draw.textlength(name, label) > cfg.width:
            name = name[:-4] + "..."
        draw.text(
            (x + cfg.width // 2, y + cfg.height + 8),
            name,
            "#cccccc",
            label,
            anchor="mt",
        )
        count += 1
    if not count or (count < len(state.photos) and state.output is not None):
        return None
    actual, _, _ = layout(count, state.title, cfg)
    if actual != size:
        width, height = actual
        sheet = sheet.crop((0, 0, width, height))
    return sheet, state.signature if count == len(state.photos) else INCOMPLETE


class SnapshotChanged(Exception):
    """A writer changed the roll while it was being processed."""


def rebuild(folder: Path, state: Snapshot, cfg: Settings, warn) -> Snapshot | None:
    if os.name != "posix":
        raise OSError("Directory locking requires POSIX")
    import fcntl

    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if inspect(folder, cfg) != state:
            raise SnapshotChanged
        if not needs_update(folder, state, force=True):
            return None
        target = folder / SHEET_NAME
        if not state.photos:
            target.unlink()
            return replace(state, output=None)
        rendered = render(state, cfg, warn)
        if rendered is None:
            if inspect(folder, cfg) != state:
                raise SnapshotChanged
            return None
        sheet, marker = rendered
        with NamedTemporaryFile(dir=folder, delete_on_close=False) as out:
            sheet.save(out, "JPEG", quality=cfg.quality, subsampling=0, comment=marker)
            out.close()
            if inspect(folder, cfg) != state:
                raise SnapshotChanged
            os.replace(out.name, target)
        return replace(state, output=stamp(target.lstat()))
    finally:
        os.close(lock)
