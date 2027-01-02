"""The browser TIFF decoder (static/tiff.js), run in Node.

Fixtures come from tests/tiff_fixtures.py, written byte by byte, and from Pillow. Each
decoded thumbnail is compared with the exact area average of the known pixels, and with
Pillow's own thumbnail, which scales with another filter.
"""

import base64
import io
import json
import random
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from PIL import Image, ImageCms

from tests.support import NODE, ROOT
from tests.tiff_fixtures import area_average, pattern, write_tiff

SCRIPT = ROOT / "tests" / "js" / "decode_tiff.mjs"


@unittest.skipUnless(NODE, "Node is not installed")
class TiffDecoderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def decode(self, *paths):
        out = subprocess.run(
            [NODE, SCRIPT, *map(str, paths)],
            capture_output=True,
            text=True,
            timeout=600,
            check=True,
        ).stdout
        return [json.loads(line) for line in out.splitlines()]

    def fixture(self, name, **kwargs):
        path = self.dir / f"{name}.tif"
        return path, write_tiff(path, **kwargs)

    def assert_close(self, got, expected, *, mean, worst=255, p95=255, label):
        # Resampling filters disagree at hard edges (a few % of the pixels here), so a
        # percentile bounds the rest.
        diffs = sorted(abs(a - b) for g, e in zip(got, expected) for a, b in zip(g, e))
        self.assertEqual(len(got), len(expected), label)
        self.assertLessEqual(sum(diffs) / len(diffs), mean, label)
        self.assertLessEqual(diffs[int(len(diffs) * 0.95)], p95, label)
        self.assertLessEqual(diffs[-1], worst, label)

    @staticmethod
    def thumb(result):
        data, channels = base64.b64decode(result["pixels"]), result["channels"]
        return [list(data[i : i + channels]) for i in range(0, len(data), channels)]

    def test_independent_fixtures_decode_to_the_expected_pixels(self):
        cases = {
            "rgb8-le-lzw-strips": dict(
                width=600, height=400, compression=5, rows_per_strip=37
            ),
            "rgb8-be-none": dict(width=600, height=400, order=">", rows_per_strip=50),
            "rgb16-le-deflate-predictor": dict(
                width=600,
                height=400,
                bits=16,
                compression=8,
                predictor=2,
                rows_per_strip=40,
            ),
            "rgb16-be-lzw-predictor": dict(
                width=600,
                height=400,
                bits=16,
                order=">",
                compression=5,
                predictor=2,
                rows_per_strip=40,
            ),
            "rgb16-be-none-one-strip": dict(width=600, height=400, bits=16, order=">"),
            "gray8-le-packbits": dict(
                width=600, height=400, samples=1, compression=32773, rows_per_strip=64
            ),
            "gray16-be-deflate": dict(
                width=600,
                height=400,
                samples=1,
                bits=16,
                order=">",
                compression=8,
                rows_per_strip=80,
            ),
            "tiles-rgb16-be-deflate": dict(
                width=600, height=400, bits=16, order=">", compression=8, tile=(128, 64)
            ),
            "tiles-rgb8-le-lzw-predictor": dict(
                width=600, height=400, compression=5, predictor=2, tile=(64, 64)
            ),
            "tiles-gray16-le-none": dict(
                width=600, height=400, samples=1, bits=16, tile=(256, 256)
            ),
            "small-not-enlarged": dict(width=90, height=60, compression=8),
        }
        written = {name: self.fixture(name, **kw) for name, kw in cases.items()}
        results = {
            Path(r["path"]).stem: r
            for r in self.decode(*(p for p, _ in written.values()))
        }
        for name, kw in cases.items():
            with self.subTest(name):
                result, (path, pixels) = results[name], written[name]
                self.assertNotIn("error", result)
                self.check_tags(path, kw)
                w, h = kw["width"], kw["height"]
                scale = min(1, 480 / w, 320 / h)
                size = (max(1, round(w * scale)), max(1, round(h * scale)))
                self.assertEqual((result["width"], result["height"]), size)
                channels = kw.get("samples", 3)
                expected = area_average(pixels, w, h, channels, kw.get("bits", 8), size)
                # The same algorithm in Python: only rounding of halves may differ.
                self.assert_close(
                    self.thumb(result), expected, mean=0.1, worst=1, label=name
                )
                # Pillow decodes the file independently and scales with Lanczos; for 16 bits
                # it also keeps the high byte where the decoder divides by 257.
                with Image.open(path) as image:
                    reference = self.pillow_thumbnail(image, size, channels)
                self.assert_close(
                    self.thumb(result), reference, mean=3, p95=8, label=name
                )

    def check_tags(self, path, kw):
        """The fixture really has the tags the test means: read back by Pillow."""
        head = path.read_bytes()[:4]
        self.assertEqual(head, b"MM\x00*" if kw.get("order") == ">" else b"II*\x00")
        with Image.open(path) as image:
            tags = image.tag_v2
            self.assertEqual(tags[259], kw.get("compression", 1))
            self.assertEqual(tags.get(317, 1), kw.get("predictor", 1))
            self.assertEqual(tags[258], (kw.get("bits", 8),) * kw.get("samples", 3))
            if "tile" in kw:
                self.assertEqual((tags[322], tags[323]), kw["tile"])
                self.assertNotIn(273, tags)
            else:
                self.assertNotIn(322, tags)

    @staticmethod
    def pillow_thumbnail(image, size, channels):
        if image.mode.startswith("I;16") or image.mode == "I":
            image = image.convert("I").point(lambda v: v / 257).convert("L")
        image = image.convert("L" if channels == 1 else "RGB").resize(
            size, Image.Resampling.LANCZOS
        )
        data = image.tobytes()
        step = 1 if channels == 1 else 3
        return [list(data[i : i + step]) for i in range(0, len(data), step)]

    def test_smooth_scan_matches_pillow_box_filter(self):
        # Without hard edges a box filter and the decoder's area average agree, so
        # Pillow's own decode can veto any pixel.
        w, h = 640, 426
        pixels = [
            [x * 65535 // w, y * 65535 // h, (x + y) * 65535 // (w + h)]
            for y in range(h)
            for x in range(w)
        ]
        path, _ = self.fixture(
            "smooth16",
            width=w,
            height=h,
            bits=16,
            order=">",
            compression=5,
            predictor=2,
            pixels=pixels,
        )
        (result,) = self.decode(path)
        with Image.open(path) as image:
            self.assertEqual(
                image.mode, "RGB"
            )  # Pillow keeps the high byte of 16-bit RGB
            box = image.resize(
                (result["width"], result["height"]), Image.Resampling.BOX
            ).tobytes()
        reference = [list(box[i : i + 3]) for i in range(0, len(box), 3)]
        self.assert_close(
            self.thumb(result), reference, mean=1, worst=2, label="smooth16"
        )

    def test_pillow_written_files(self):
        source = Image.new("RGB", (640, 427))
        source.putdata([tuple(p) for p in pattern(640, 427, 3, 8)])
        files = {}
        for compression in ("raw", "tiff_lzw", "tiff_adobe_deflate", "packbits"):
            files[compression] = self.dir / f"pillow-{compression}.tif"
            source.save(files[compression], compression=compression)
        gray16 = Image.new("I;16", (500, 300))
        gray16.putdata([p[0] for p in pattern(500, 300, 1, 16)])
        files["gray16"] = self.dir / "pillow-gray16.tif"
        gray16.save(files["gray16"])
        results = {Path(r["path"]).stem: r for r in self.decode(*files.values())}
        for name, path in files.items():
            with self.subTest(name), Image.open(path) as image:
                result = results[path.stem]
                self.assertNotIn("error", result)
                size = (result["width"], result["height"])
                reference = self.pillow_thumbnail(image, size, result["channels"])
                self.assert_close(
                    self.thumb(result), reference, mean=3, p95=8, label=name
                )

    def test_orientation_alpha_and_white_is_zero(self):
        rotated, _ = self.fixture("rotated", width=600, height=400, orientation=6)
        gray, pixels = self.fixture(
            "white-is-zero", width=60, height=40, samples=1, photometric=0
        )
        rgba, rgba_pixels = self.fixture(
            "rgba", width=60, height=40, samples=4, extra_samples=[2]
        )
        results = {Path(r["path"]).stem: r for r in self.decode(rotated, gray, rgba)}
        # Turned a quarter, the thumbnail must fit 480 × 320 once rotated: 320 high, 213 wide here.
        self.assertEqual(
            (
                results["rotated"]["orientation"],
                results["rotated"]["width"],
                results["rotated"]["height"],
            ),
            (6, 320, 213),
        )
        self.assertEqual(self.thumb(results["white-is-zero"])[5], [255 - pixels[5][0]])
        r, g, b, a = rgba_pixels[7]
        expected = [round(v * a / 255 + 0x19 * (1 - a / 255)) for v in (r, g, b)]
        self.assert_close(
            [self.thumb(results["rgba"])[7]], [expected], mean=1, worst=1, label="alpha"
        )

    def test_icc_profile_is_embedded_in_the_png(self):
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        tagged, _ = self.fixture("tagged", width=60, height=40, icc=srgb)
        gray_on_rgb = self.dir / "gray-profile.icc"
        gray_on_rgb.write_bytes(srgb[:16] + b"GRAY" + srgb[20:])
        mismatched, _ = self.fixture(
            "mismatched", width=60, height=40, icc=gray_on_rgb.read_bytes()
        )
        broken, _ = self.fixture(
            "broken", width=60, height=40, icc=b"not a profile" * 20
        )
        results = {
            Path(r["path"]).stem: r for r in self.decode(tagged, mismatched, broken)
        }
        good = results["tagged"]
        self.assertEqual(base64.b64decode(good["profile"]), srgb)
        with Image.open(io.BytesIO(base64.b64decode(good["png"]))) as png:
            self.assertEqual(png.info["icc_profile"], srgb)
            self.assertEqual(
                list(png.tobytes()), list(base64.b64decode(good["pixels"]))
            )
        self.assertEqual(
            (results["mismatched"]["profile"], results["mismatched"]["profileIssue"]),
            (None, "mismatched"),
        )
        self.assertEqual(
            (results["broken"]["profile"], results["broken"]["profileIssue"]),
            (None, "unreadable"),
        )

    def test_linear_test_profile_is_valid(self):
        profile = base64.b64decode(
            subprocess.run(
                [NODE, SCRIPT, "--profile"], capture_output=True, text=True, check=True
            ).stdout
        )
        linear = ImageCms.ImageCmsProfile(io.BytesIO(profile))
        grey = ImageCms.profileToProfile(
            Image.new("RGB", (1, 1), (128, 128, 128)),
            linear,
            ImageCms.createProfile("sRGB"),
        )
        self.assertAlmostEqual(grey.getpixel((0, 0))[0], 188, delta=2)

    def test_unsupported_and_damaged_files_are_refused_by_name(self):
        good = dict(width=64, height=48)
        cases = {}

        def case(name, message, **kw):
            path, _ = self.fixture(name, **{**good, **kw})
            cases[name] = (path, message)

        case("cmyk", "CMYK is not supported", samples=4, photometric=5)
        case("palette", "palette colours is not supported", samples=1, photometric=3)
        case("ycbcr", "YCbCr is not supported", photometric=6)
        case("planar", "Separate colour planes", tags={284: ("SHORT", [2])})
        case(
            "float",
            "Floating-point or signed samples",
            tags={339: ("SHORT", [3, 3, 3])},
        )
        case("jpeg", "JPEG compression is not supported", tags={259: ("SHORT", [7])})
        case("ccitt", "CCITT fax compression", tags={259: ("SHORT", [4])})
        case("zstd", "Zstandard compression", tags={259: ("SHORT", [50000])})
        case("one-bit", "1-bit samples", tags={258: ("SHORT", [1, 1, 1])})
        case("float-predictor", "floating-point predictor", tags={317: ("SHORT", [3])})
        case(
            "too-many-pixels",
            "megapixels; the limit is 500",
            tags={256: ("LONG", [30000]), 257: ("LONG", [20000])},
        )
        case(
            "too-wide",
            "wider or taller than 1,000,000",
            tags={256: ("LONG", [2_000_000]), 257: ("LONG", [1])},
        )
        case("offsets-outside", "outside the file", tags={273: ("LONG", [10**9])})
        case(
            "counts-outside",
            "outside the file",
            compression=8,
            tags={279: ("LONG", [10**6])},
        )
        case("strips-missing", "strips are missing", tags={273: None})
        case("huge-strip-table", "too large", tags={273: ("LONG", [8] * 5_000_000)})
        case(
            "short-data",
            "shorter than its image rows",
            data_hook=lambda chunks: [c[: len(c) // 2] for c in chunks],
        )
        case(
            "lzw-garbage",
            "LZW data is invalid",
            compression=5,
            data_hook=lambda chunks: [b"\x96\x00" + bytes(64) for _ in chunks],
        )
        case(
            "deflate-garbage",
            "Deflate data is invalid",
            compression=8,
            data_hook=lambda chunks: [b"x\x9c" + b"\xff" * 50 for _ in chunks],
        )
        case(
            "big-compressed-strip",
            "Compressed strips larger than 64 MiB",
            compression=8,
            tags={
                256: ("LONG", [10000]),
                257: ("LONG", [10000]),
                278: ("LONG", [10000]),
            },
        )
        case(
            "big-tiles",
            "Tiles larger than 64 MiB",
            tile=(16, 16),
            tags={322: ("LONG", [8192]), 323: ("LONG", [8192])},
        )
        case(
            "tiles-past-the-image",
            "Tiles much larger than the image",
            tile=(16, 16),
            samples=1,
            compression=8,
            tags={
                256: ("LONG", [16_000]),
                257: ("LONG", [1]),
                323: ("LONG", [2**22]),
                324: ("LONG", [8] * 1000),
                325: ("LONG", [99] * 1000),
            },
        )
        for name, data, message in [
            ("not-tiff", b"\x89PNG\r\n\x1a\n" + bytes(64), "not a TIFF file"),
            (
                "bigtiff",
                b"II+\x00\x08\x00\x00\x00" + bytes(64),
                "BigTIFF is not supported",
            ),
            ("empty", b"", "not a TIFF file"),
            ("directory-outside", b"II*\x00\xff\xff\xff\x7f", "outside the file"),
            (
                "zero-entries",
                b"II*\x00\x08\x00\x00\x00\x00\x00",
                "image directory is invalid",
            ),
        ]:
            path = self.dir / f"{name}.tif"
            path.write_bytes(data)
            cases[name] = (path, message)
        results = {
            Path(r["path"]).stem: r
            for r in self.decode(*(p for p, _ in cases.values()))
        }
        for name, (_, message) in cases.items():
            with self.subTest(name):
                self.assertEqual(results[name].get("kind"), "TiffError", results[name])
                self.assertIn(message, results[name]["error"])
                self.assertLess(results[name]["ms"], 5000)

    def test_inflating_past_the_strip_stops_at_its_size(self):
        # A 64 × 48 RGB strip needs 9 KB; this one inflates to 1 GB of zeros.
        bomb = zlib.compressobj()
        data = b"".join(bomb.compress(bytes(2**20)) for _ in range(1024)) + bomb.flush()
        path, _ = self.fixture(
            "bomb", width=64, height=48, compression=8, data_hook=lambda chunks: [data]
        )
        (result,) = self.decode(path)
        self.assertNotIn("error", result)
        self.assertEqual(set(base64.b64decode(result["pixels"])), {0})

    def test_a_strip_is_read_only_as_far_as_its_rows_need(self):
        # 4000 strips of one row in the same place, and each says it has 32 MiB.
        rows, size = 4000, 2**25
        row = zlib.compress(bytes(64))
        path, _ = self.fixture(
            "long-counts",
            width=64,
            height=48,
            samples=1,
            compression=8,
            tags={
                257: ("LONG", [rows]),
                278: ("LONG", [1]),
                273: ("LONG", [8] * rows),
                279: ("LONG", [size] * rows),
            },
            data_hook=lambda chunks: [row + bytes(size)],
        )
        (result,) = self.decode(path)
        self.assertNotIn("error", result)
        self.assertLess(result["ms"], 5000)

    def test_damaged_copies_never_hang_or_crash(self):
        sources = [
            self.fixture("lzw", width=80, height=60, compression=5, rows_per_strip=7)[
                0
            ],
            self.fixture(
                "deflate16",
                width=80,
                height=60,
                bits=16,
                order=">",
                compression=8,
                predictor=2,
                tile=(32, 32),
            )[0],
            self.fixture(
                "packbits",
                width=80,
                height=60,
                samples=1,
                compression=32773,
                rows_per_strip=9,
            )[0],
        ]
        rng = random.Random(1)
        damaged = []
        for i in range(240):
            data = bytearray(sources[i % 3].read_bytes())
            for _ in range(rng.randint(1, 8)):
                at = rng.randrange(len(data))
                data[at] = rng.randrange(256) if rng.random() < 0.7 else data[at] ^ 0xFF
            if rng.random() < 0.2:
                data = data[: rng.randrange(8, len(data))]
            path = self.dir / f"damaged-{i}.tif"
            path.write_bytes(bytes(data))
            damaged.append(path)
        for result in self.decode(*damaged):
            with self.subTest(Path(result["path"]).name):
                self.assertLess(result["ms"], 5000)
                if "error" in result:
                    self.assertEqual(result["kind"], "TiffError", result)


if __name__ == "__main__":
    unittest.main()
