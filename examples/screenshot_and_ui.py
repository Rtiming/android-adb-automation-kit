#!/usr/bin/env python3
"""
Example: identity-checked screenshot and an exact UI tap with the v0.2 library.

    pip install -e .
    python examples/screenshot_and_ui.py SERIAL com.android.settings "Display"

SERIAL is an exact `adb devices -l` serial or a registered `profile:NAME`
(see docs/wireless-adb.md). Nothing is tapped unless exactly one enabled element
of the given package has that exact text.
"""

import json
import sys
import tempfile
from pathlib import Path

from android_adb_kit import AdbTarget, adb_binary
from android_adb_kit import screen, ui
from android_adb_kit.resolver import resolve


def target_for(serial: str) -> AdbTarget:
    binary = adb_binary()
    if serial.startswith("profile:"):
        # Verifies ro.serialno and pins the transport id; reconnects wireless ADB if needed.
        return AdbTarget.from_profile(binary, resolve(serial, binary=binary))
    return AdbTarget(serial, binary=binary)


def main(serial: str, package: str, text: str) -> None:
    target = target_for(serial)
    print("hardware serial:", target.identity())

    shot = Path(tempfile.gettempdir()) / "adbkit-example.png"
    print(json.dumps(screen.screenshot(target, shot)))

    nodes = ui.snapshot(target, package)
    print(f"{len(nodes)} nodes in {package}; first texts:",
          [n["text"] for n in nodes if n["text"]][:10])

    print(json.dumps(ui.tap(target, package, text=text)))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
