import io
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest import mock

from android_adb_kit import screen


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)


PNG = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(b"\0\xff\0\0")) + chunk(b"IEND", b""))


class ScreenshotTests(unittest.TestCase):
    def test_screenshot_uses_one_binary_call_and_replaces_only_after_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "截图 空格.png"
            dest.write_bytes(b"old")
            proc = subprocess.CompletedProcess([], 0, stdout=PNG, stderr=b"")
            with mock.patch.object(subprocess, "run", return_value=proc) as run:
                result = screen.screenshot(["adb", "-s", "chosen"], dest)
            self.assertEqual(run.call_args.args[0], ["adb", "-s", "chosen", "exec-out", "screencap", "-p"])
            run.assert_called_once()
            self.assertNotIn("text", run.call_args.kwargs)
            self.assertEqual(dest.read_bytes(), PNG)
            self.assertEqual((result["width"], result["height"]), (1, 1))
            self.assertEqual(list(Path(tmp).iterdir()), [dest])

    def test_opt_in_conversion_preserves_aspect_ratio_and_png_default(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is needed only for optional conversions")
        png = io.BytesIO()
        Image.new('RGB', (40, 20), 'navy').save(png, format='PNG')
        data = png.getvalue()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, data, b'')
        ) as run:
            root = Path(tmp)
            screen.screenshot(['adb'], root / 'raw.png')
            self.assertEqual((root / 'raw.png').read_bytes(), data)
            receipt = screen.screenshot(['adb'], root / 'small.jpg', max_edge=10, format='jpeg')
            self.assertEqual((receipt['width'], receipt['height']), (10, 5))
            with Image.open(root / 'small.jpg') as image:
                self.assertEqual((image.format, image.size), ('JPEG', (10, 5)))
            self.assertEqual(run.call_count, 2)

    def test_failure_or_truncation_preserves_existing_file(self):
        for code, data in ((1, PNG), (0, PNG[:-5]), (0, b"not a screenshot"), (0, PNG[:-17] + b"bad" + PNG[-14:])):
            with self.subTest(code=code, length=len(data)), tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "screen.png"
                dest.write_bytes(b"keep")
                proc = subprocess.CompletedProcess([], code, stdout=data, stderr=b"device offline")
                with mock.patch.object(subprocess, "run", return_value=proc), \
                        self.assertRaises((RuntimeError, ValueError)):
                    screen.screenshot(["adb"], dest)
                self.assertEqual(dest.read_bytes(), b"keep")
                self.assertEqual(list(Path(tmp).iterdir()), [dest])

    def test_invalid_options_never_call_adb(self):
        with mock.patch.object(subprocess, 'run') as run:
            for options in ({'format': 'gif'}, {'max_edge': 0}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    screen.screenshot(['adb'], 'x.png', **options)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
