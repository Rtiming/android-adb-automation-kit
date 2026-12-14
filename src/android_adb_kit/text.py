"""Replace the value of one Android input field via accessibility and verify it exactly.

Text is read from stdin (never from argv), written once with uiautomator2's
``set_text`` and read back for a local comparison; the receipt only says
``verified`` or ``unverified`` and never echoes the value. Requires the optional
``uiautomator2`` dependency (``pip install "android-adb-automation-kit[ui]"``).
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from .transport import AdbTarget, tcp_address
from .ui import run


def foreground_packages(command):
    """Packages with a resumed activity on any display (multi-window aware)."""
    fields = r'^[[:space:]]*(topResumedActivity|mResumedActivity|ResumedActivity)[[:space:]]*[:=]'
    output = run(command, ["shell", f"dumpsys activity activities | grep -E '{fields}' || true"])
    return set(re.findall(r"(?m)^\s*(?:topResumedActivity|m?ResumedActivity)\s*[:=].*?\bu\d+\s+([\w.]+)/",
                          output.decode(errors="replace")))


def uia_device(target, adbutils):
    host, port = tcp_address(target.server)
    client = adbutils.AdbClient(host=host, port=port)
    if target.transport_id is not None:
        return client.device(transport_id=target.transport_id)
    return client.device(serial=target.serial)


def connect(target):
    """Return a uiautomator2 device whose text writes are never retried."""
    try:
        import adbutils
        import uiautomator2
        from uiautomator2.core import _jsonrpc_call
    except ImportError:
        raise RuntimeError('ui-type needs uiautomator2: pip install "android-adb-automation-kit[ui]"') from None

    target = AdbTarget.from_command(target)

    class SingleWriteDevice(uiautomator2.Device):
        def jsonrpc_call(self, method, params=None, timeout=10):
            if method in {'setText', 'clearTextField'}:
                # uiautomator2 restarts its service and resends an RPC after some HTTP errors;
                # when a write's outcome is unknown we must stop instead.
                return _jsonrpc_call(self._dev, self._device_server_port, method, params, timeout, False)
            return super().jsonrpc_call(method, params, timeout)

    return SingleWriteDevice(uia_device(target, adbutils))


def replace_text(device, command, package, selector, ordinal, expected_count, text):
    """Write ``text`` into the ``ordinal``-th matching field; return whether the read-back matches."""
    candidates = device(className="android.widget.EditText", packageName=package, **selector)
    count = candidates.count
    if count != expected_count:
        raise ValueError(f"Expected {expected_count} input field(s), found {count}.")
    field = candidates[ordinal - 1]
    if not field.info.get("enabled"):
        raise ValueError("The target input field is not editable.")
    if package not in foreground_packages(command):
        raise RuntimeError("The target app left the foreground; nothing was written.")
    try:
        field.set_text(text)
        return field.get_text() == text and package in foreground_packages(command)
    except Exception:
        raise RuntimeError("The write could not be confirmed; check the screen before acting again.") from None


def main(command, argv):
    parser = argparse.ArgumentParser(prog='adbkit ui-type',
                                     description="Fill one Android input field from stdin and verify the read-back locally.")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--package")
    scope.add_argument("--infer-package", action="store_true", help="use the single foreground app")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--id", help="full Android resource-id")
    target.add_argument("--focused", action="store_true", help="the single focused input field")
    target.add_argument("--field", type=int, help="1-based index among input fields")
    parser.add_argument("--expect-fields", type=int, help="total number of input fields (required with --field)")
    args = parser.parse_args(argv)
    if args.field is not None:
        if args.expect_fields is None or not 1 <= args.field <= args.expect_fields:
            parser.error("--field needs a valid --expect-fields; indexes start at 1")
    elif args.expect_fields is not None:
        parser.error("--expect-fields can only be used with --field")
    if sys.stdin.isatty():
        parser.error("provide the text on standard input")
    try:
        text = sys.stdin.buffer.read().decode("utf-8")
    except UnicodeError:
        raise ValueError("Input text must be UTF-8.") from None
    foreground = foreground_packages(command)
    if args.infer_package:
        if len(foreground) != 1:
            raise RuntimeError("Cannot determine a single foreground app; pass --package explicitly.")
        args.package = next(iter(foreground))
    if args.package not in foreground:
        raise RuntimeError("The target app is not in the foreground; nothing was written.")

    selector = {"resourceId": args.id} if args.id is not None else {}
    if args.focused:
        selector["focused"] = True
    device = connect(AdbTarget.from_command(command))
    verified = replace_text(device, command, args.package, selector,
                            args.field or 1, args.expect_fields or 1, text)
    print(json.dumps({"status": "verified" if verified else "unverified",
                      "package": args.package, "verified": verified}))
    return 0 if verified else 1
