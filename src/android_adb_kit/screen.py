"""One-call binary screenshots: ``adb exec-out screencap -p`` straight into a validated PNG.

The PNG is fully validated (signature, chunk CRCs, IHDR/IDAT/IEND) before it
atomically replaces the destination, so a failed or truncated capture never
overwrites an existing file. Down-scaling and JPEG output are optional and need
Pillow (``pip install "android-adb-automation-kit[image]"``).
"""
from __future__ import annotations

import io
import os
from pathlib import Path
import struct
import tempfile
import zlib

from .transport import AdbTarget

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_dimensions(data: bytes) -> tuple[int, int]:
    """Return ``(width, height)`` of a complete, CRC-valid PNG or raise ``ValueError``."""
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("The screenshot is not a PNG; the destination was left untouched.")
    offset = 8
    dimensions = None
    has_pixels = False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        tag = data[offset + 4:offset + 8]
        end = offset + 8 + length
        if end + 4 > len(data):
            break
        chunk = data[offset + 8:end]
        crc = struct.unpack(">I", data[end:end + 4])[0]
        if zlib.crc32(tag + chunk) & 0xffffffff != crc:
            raise ValueError("Screenshot PNG checksum failed; the destination was left untouched.")
        if tag == b"IHDR" and offset == 8 and length == 13:
            dimensions = struct.unpack(">II", chunk[:8])
        if tag == b"IDAT" and length:
            has_pixels = True
        if tag == b"IEND" and length == 0 and end + 4 == len(data) and dimensions and has_pixels:
            if min(dimensions) > 0:
                return dimensions
        offset = end + 4
    raise ValueError("Screenshot PNG is incomplete; the destination was left untouched.")


def capture(command, timeout=30) -> bytes:
    """Return the raw PNG bytes of the current screen."""
    result = AdbTarget.from_command(command).exec_out("screencap", "-p", timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip() or "ADB screenshot failed")
    png_dimensions(result.stdout)
    return result.stdout


def screenshot(command, destination, *, max_edge=None, format='png') -> dict:
    """Save a screenshot to ``destination`` and return ``{status, path, bytes, width, height}``."""
    if format not in {'png', 'jpeg'}:
        raise ValueError("format must be 'png' or 'jpeg'")
    if max_edge is not None and not 1 <= max_edge <= 16384:
        raise ValueError('max_edge must be between 1 and 16384 pixels')
    result = AdbTarget.from_command(command).exec_out("screencap", "-p", timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip() or "ADB screenshot failed")
    data = result.stdout
    width, height = png_dimensions(data)
    if format == 'jpeg' or (max_edge is not None and max(width, height) > max_edge):
        try:
            from PIL import Image
        except ImportError:
            raise RuntimeError('Scaling or JPEG output needs Pillow: '
                               'pip install "android-adb-automation-kit[image]"') from None
        output = io.BytesIO()
        with Image.open(io.BytesIO(data)) as image:
            if max_edge is not None:
                image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            if format == 'jpeg':
                image = image.convert('RGB')
                image.save(output, format='JPEG', quality=85)
            else:
                image.save(output, format='PNG')
            width, height = image.size
        data = output.getvalue()
    destination = Path(destination).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".android-screen-", suffix=f".{format}", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        os.replace(temp_name, destination)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return {"status": "ok", "path": str(destination), "bytes": len(data), "width": width, "height": height}
