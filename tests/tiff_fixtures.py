"""TIFF files written byte by byte, without Pillow, for the browser decoder's tests.

The writer puts exactly the tags it is given into the file, so tests can make byte
orders, tiles, predictors and damaged values that Pillow would not write.
"""

import struct
import zlib

TYPES = {
    "BYTE": (1, "B"),
    "ASCII": (2, "B"),
    "SHORT": (3, "H"),
    "LONG": (4, "I"),
    "UNDEFINED": (7, "B"),
}


def linear_profile() -> bytes:
    """An ICC v2 RGB profile with gamma 1.0 and sRGB primaries: 128 in it is about
    188 in sRGB, so a test sees whether the profile was applied."""

    def s15(v):
        return round(v * 65536)

    def xyz(x, y, z):
        return struct.pack(">4sI3i", b"XYZ ", 0, s15(x), s15(y), s15(z))

    desc = struct.pack(">4sII", b"desc", 0, 7) + b"linear\0" + bytes(79)
    bodies = {
        b"desc": desc + bytes(-len(desc) % 4),
        b"wtpt": xyz(0.9642, 1, 0.8249),
        b"rXYZ": xyz(0.4361, 0.2225, 0.0139),
        b"gXYZ": xyz(0.3851, 0.7169, 0.0971),
        b"bXYZ": xyz(0.1431, 0.0606, 0.7141),
        b"rTRC": struct.pack(">4sIIH2x", b"curv", 0, 1, 0x0100),
        b"cprt": struct.pack(">4sI4s", b"text", 0, b"PD\0\0"),
    }
    names = [*bodies, b"gTRC", b"bTRC"]
    at, placed, data = 128 + 4 + 12 * len(names), {}, b""
    for name, body in bodies.items():
        placed[name] = (at + len(data), len(body))
        data += body
    placed[b"gTRC"] = placed[b"bTRC"] = placed[b"rTRC"]
    table = struct.pack(">I", len(names)) + b"".join(
        struct.pack(">4sII", name, *placed[name]) for name in names
    )
    size = 128 + len(table) + len(data)
    header = struct.pack(
        ">II4s4s4s4s12x4s",
        size,
        0,
        bytes([2, 0x10, 0, 0]),
        b"mntr",
        b"RGB ",
        b"XYZ ",
        b"acsp",
    )
    header = header.ljust(68, b"\0") + struct.pack(
        ">3i", s15(0.9642), s15(1), s15(0.8249)
    )
    return header.ljust(128, b"\0") + table + data


def pattern(width, height, channels, bits):
    """Smooth gradients with a few hard edges, as sample values per pixel."""
    top = (1 << bits) - 1
    pixels = []
    for y in range(height):
        for x in range(width):
            values = [
                x * top // max(1, width - 1),
                y * top // max(1, height - 1),
                top if (x // 37 + y // 23) % 2 else top // 5,
                top - (x * y) % (top + 1),
            ]
            pixels.append(values[:channels])
    return pixels


def area_average(pixels, width, height, channels, bits, scale_to):
    """The thumbnail the decoder should make: each target pixel averages the source
    pixels that map to it, scaled to 8 bits."""
    tw, th = scale_to
    sums = [[0.0] * channels for _ in range(tw * th)]
    counts = [0] * (tw * th)
    for y in range(height):
        ty = y * th // height
        for x in range(width):
            cell = ty * tw + x * tw // width
            counts[cell] += 1
            for c in range(channels):
                sums[cell][c] += pixels[y * width + x][c]
    top = (1 << bits) - 1
    return [
        [round(s / counts[cell] / top * 255) for s in sums[cell]]
        for cell in range(tw * th)
    ]


def lzw(data: bytes) -> bytes:
    """TIFF LZW: MSB-first codes, 9 to 12 bits, early change, a clear code first."""
    out, buffer, bits = bytearray(), 0, 0

    def emit(code, width):
        nonlocal buffer, bits
        buffer = (buffer << width) | code
        bits += width
        while bits >= 8:
            bits -= 8
            out.append((buffer >> bits) & 255)

    table = {bytes([i]): i for i in range(256)}
    width, next_code = 9, 258
    emit(256, width)
    current = b""
    for byte in data:
        candidate = current + bytes([byte])
        if candidate in table:
            current = candidate
            continue
        emit(table[current], width)
        table[candidate] = next_code
        next_code += 1
        # The decoder's table is one entry behind, so it widens at (1 << width) - 1.
        if next_code >= 1 << width and width < 12:
            width += 1
        if next_code >= 4094:
            emit(256, width)
            table = {bytes([i]): i for i in range(256)}
            width, next_code = 9, 258
        current = bytes([byte])
    if current:
        emit(table[current], width)
        # The decoder adds an entry for this code too, and may widen before the end code.
        if next_code + 1 >= 1 << width and width < 12:
            width += 1
    emit(257, width)
    if bits:
        out.append((buffer << (8 - bits)) & 255)
    return bytes(out)


def packbits(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        run = 1
        while i + run < len(data) and run < 128 and data[i + run] == data[i]:
            run += 1
        if run >= 3:
            out += bytes([257 - run, data[i]])
            i += run
            continue
        literal = data[i : i + min(128, len(data) - i)]
        out += bytes([len(literal) - 1]) + literal
        i += len(literal)
    return bytes(out)


def predict(rows: list[list[int]], samples: int) -> list[list[int]]:
    """Horizontal differencing, the inverse of TIFF predictor 2."""
    return [
        [v if i < samples else v - row[i - samples] for i, v in enumerate(row)]
        for row in rows
    ]


def write_tiff(
    path,
    *,
    width,
    height,
    samples=3,
    bits=8,
    order="<",
    compression=1,
    predictor=1,
    tile=None,
    rows_per_strip=None,
    photometric=None,
    extra_samples=None,
    orientation=None,
    icc=None,
    pixels=None,
    tags=None,
    data_hook=None,
):
    """Write a TIFF and return its sample values per pixel."""
    pixels = pixels or pattern(width, height, samples, bits)
    sample = {8: "B", 16: "H"}[bits]
    top = (1 << bits) - 1

    def encode(values):
        raw = struct.pack(f"{order}{len(values)}{sample}", *[v & top for v in values])
        if compression == 1:
            return raw
        if compression == 5:
            return lzw(raw)
        if compression == 8:
            return zlib.compress(raw)
        if compression == 32773:
            return packbits(raw)
        raise ValueError(compression)

    def chunk(x0, y0, w, h):
        rows = []
        for y in range(y0, y0 + h):
            row = []
            for x in range(x0, x0 + w):
                inside = x < width and y < height
                row += pixels[y * width + x] if inside else [0] * samples
            rows.append(row)
        if predictor == 2:
            rows = predict(rows, samples)
        return encode([v for row in rows for v in row])

    chunks = []
    if tile:
        tw, th = tile
        for ty in range(0, height, th):
            for tx in range(0, width, tw):
                chunks.append(chunk(tx, ty, tw, th))
    else:
        rps = rows_per_strip or height
        for y in range(0, height, rps):
            chunks.append(chunk(0, y, width, min(rps, height - y)))
    if data_hook:
        chunks = data_hook(chunks)

    entries = {
        256: ("LONG", [width]),
        257: ("LONG", [height]),
        258: ("SHORT", [bits] * samples),
        259: ("SHORT", [compression]),
        262: (
            "SHORT",
            [photometric if photometric is not None else (2 if samples >= 3 else 1)],
        ),
        277: ("SHORT", [samples]),
    }
    if predictor != 1:
        entries[317] = ("SHORT", [predictor])
    if extra_samples:
        entries[338] = ("SHORT", extra_samples)
    if orientation:
        entries[274] = ("SHORT", [orientation])
    if icc:
        entries[34675] = ("UNDEFINED", list(icc))
    offsets_tag, counts_tag = (324, 325) if tile else (273, 279)
    if tile:
        entries[322] = ("LONG", [tile[0]])
        entries[323] = ("LONG", [tile[1]])
    else:
        entries[278] = ("LONG", [rows_per_strip or height])
    entries[offsets_tag] = ("LONG", [0] * len(chunks))
    entries[counts_tag] = ("LONG", [len(c) for c in chunks])
    for tag, value in (tags or {}).items():
        if value is None:
            entries.pop(tag, None)
        else:
            entries[tag] = value

    # Layout: header, pixel data, then the directory and its out-of-line values.
    data = bytearray(b"II*\x00" if order == "<" else b"MM\x00*")
    data += b"\0\0\0\0"
    offsets = []
    for c in chunks:
        offsets.append(len(data))
        data += c
        if len(data) % 2:
            data += b"\0"
    if offsets_tag in entries and entries[offsets_tag][1] == [0] * len(chunks):
        entries[offsets_tag] = ("LONG", offsets)
    ifd = len(data)
    struct.pack_into(f"{order}I", data, 4, ifd)
    tags_sorted = sorted(entries.items())
    extra_at = ifd + 2 + len(tags_sorted) * 12 + 4
    table, extra = bytearray(struct.pack(f"{order}H", len(tags_sorted))), bytearray()
    for tag, (kind, values) in tags_sorted:
        code, fmt = TYPES[kind]
        payload = struct.pack(f"{order}{len(values)}{fmt}", *values)
        if len(payload) <= 4:
            field = payload.ljust(4, b"\0")
        else:
            field = struct.pack(f"{order}I", extra_at + len(extra))
            extra += payload + (b"\0" if len(payload) % 2 else b"")
        table += struct.pack(f"{order}HHI", tag, code, len(values)) + field
    table += b"\0\0\0\0"
    data += table + extra
    with open(path, "wb") as f:
        f.write(data)
    return pixels
