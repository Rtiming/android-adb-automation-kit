#!/usr/bin/env python3
"""
Example: list one day of camera photos and copy them with hash verification.

    pip install -e .
    python examples/media_backup.py SERIAL 2026-09-29 ./phone-backup

The phone is never modified. Re-running reuses already verified files. The
manifest and the receipt are written into the destination folder.
"""

import json
import sys
from datetime import date, timedelta
from pathlib import Path

from android_adb_kit import AdbTarget, adb_binary, media


def main(serial: str, day: str, destination: str) -> None:
    target = AdbTarget(serial, binary=adb_binary())
    start = date.fromisoformat(day)
    until = (start + timedelta(days=1)).isoformat()

    manifest = media.inventory(target, serial, "images", start.isoformat(), until)
    out = Path(destination).expanduser().absolute()
    media.write_json(out / f"manifest-{day}.json", manifest)
    print(json.dumps(media.summarize(manifest), ensure_ascii=False, indent=2))

    if not manifest["records"]:
        print("nothing to copy")
        return
    # Review the manifest before copying everything; here we take all ids explicitly.
    receipt = media.pull(target, serial, manifest, "all", out / "originals")
    print("receipt:", receipt["receipt"])


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
