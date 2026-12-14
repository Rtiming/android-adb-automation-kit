"""``adbkit``: cross-platform ADB entry point built on the library layer.

Device selection is always explicit: ``--serial``/``-s``, ``--device NAME`` (a
registered, identity-checked profile) or ``$ADB_SERIAL``/``$ANDROID_SERIAL``.
Unknown commands are passed to ``adb`` unchanged, with binary stdout kept binary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import __version__
from .screen import screenshot
from .termux import NET_INSTALLER, net_source, termux_run
from .transport import AdbTarget, adb_binary

COMMANDS = """commands:
  screenshot [PATH] [--max-edge N] [--format png|jpeg]   one-call binary screenshot
  ui --package PKG                                       fresh UI snapshot (JSON nodes)
  ui-tap --package PKG [--text T] [--desc D] [--id ID]   tap the single exact match
  ui-type --package PKG (--id ID|--focused|--field N --expect-fields M) < text
  media-list | media-pull | media-preview                verified media inventory and copy
  storage report|junk-scan|junk-apply|clear-cache|uninstall|delete-plan|delete-apply|trash-purge|policy
  wireless devices|discover|remember|connect|resolve|pair
  termux -- CMD ARGS... | termux-script FILE|- ARGS...    run as the Termux user (run-as)
  net info|dns|tcp|http|clash ...                        read-only network probes from the phone
  install-net                                            install the probe inside Termux
  anything else                                          passed to adb unchanged
"""

DEVICE_FREE = {'wireless'}
SERVER_COMMANDS = {'kill-server', 'start-server', 'server', 'connect', 'disconnect', 'tcpip', 'usb', 'pair'}


def build_parser():
    parser = argparse.ArgumentParser(
        prog='adbkit', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Android ADB automation kit: identity-checked targets, screenshots, UI, media, '
                    'storage, wireless ADB and Termux helpers.',
        epilog=COMMANDS)
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--serial', '-s', help='exact adb serial (or profile:NAME)')
    target.add_argument('--device', help='registered device name; identity is verified and wireless ADB '
                                         'is reconnected if needed')
    parser.add_argument('--timeout', type=int, default=120,
                        help='command timeout in seconds (1-3600); also bounds the remote Termux process')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    return parser


def screenshot_label(selected, device, logical_serial):
    label = selected.get('device', device or logical_serial or '').removeprefix('profile:')
    safe = re.sub(r'[^a-zA-Z0-9_.-]', '_', label)
    if safe != label or label != label.lower() or len(safe) > 100:
        suffix = hashlib.sha256(label.encode()).hexdigest()[:16]
        safe = f'{safe[:40]}-{suffix}'
    return safe


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not 1 <= args.timeout <= 3600:
        parser.error('--timeout must be between 1 and 3600 seconds')
    if not args.command:
        parser.print_help()
        return 2
    name = args.command[0]
    if name == 'storage' and args.command[1:2] == ['policy']:
        from .storage import main as storage_main
        return storage_main(None, args.command[1:])
    if not args.device and not args.serial:
        args.serial = os.environ.get('ADB_SERIAL') or os.environ.get('ANDROID_SERIAL')
    binary = adb_binary()
    if name in DEVICE_FREE:
        if args.device:
            parser.error('wireless management does not take the global --device')
        from .wireless import main as wireless_main
        return wireless_main(args.command[1:], binary)
    selected = {}
    logical_serial = 'profile:' + args.device if args.device else args.serial
    if args.device or args.serial and args.serial.startswith('profile:'):
        if name.startswith('-') or name in SERVER_COMMANDS:
            parser.error('device names are for device commands only; manage connections with `adbkit wireless`')
        from .resolver import resolve
        selected = resolve(logical_serial, binary=binary)
        args.serial = selected['serial']
    if selected.get('transport_id') is not None:
        command = AdbTarget.from_profile(binary, selected)
    else:
        command = AdbTarget(args.serial, binary=binary)
    if name in {'ui', 'ui-tap', 'ui-type'}:
        if not args.serial:
            parser.error('UI commands need an explicit --serial or --device')
        if name == 'ui-type':
            from .text import main as type_main
            return type_main(command, args.command[1:])
        from .ui import main as ui_main
        return ui_main(command, args.command)
    if name in {'termux', 'termux-script', 'net', 'install-net'}:
        if not args.serial:
            parser.error('Termux commands need an explicit --serial or --device to avoid the wrong target.')
        tail = args.command[1:]
        if tail[:1] == ['--']:
            tail = tail[1:]
        if name == 'termux':
            return termux_run(command, tail, args.timeout)
        if name == 'net':
            return termux_run(command, ['python', '-', *tail], args.timeout, net_source())
        if name == 'install-net':
            if tail:
                parser.error('install-net takes no arguments')
            return termux_run(command, ['python', '-c', NET_INSTALLER], args.timeout, net_source())
        if not tail:
            parser.error('termux-script needs a local script path (or -) and optional arguments')
        source = sys.stdin.buffer.read() if tail[0] == '-' else Path(tail[0]).expanduser().read_bytes()
        return termux_run(command, ['bash', '-s', '--', *tail[1:]], args.timeout, source)
    if name in {'media-list', 'media-pull', 'media-preview'}:
        if not args.serial:
            parser.error('media commands need an explicit --serial or --device; check `adb devices -l` first.')
        from .media import main as media_main
        return media_main(command, logical_serial, args.command)
    if name == 'storage':
        if not args.serial:
            parser.error('storage commands need an explicit --serial or --device.')
        from .storage import main as storage_main
        return storage_main(command, args.command[1:])
    if name == 'screenshot':
        screen = argparse.ArgumentParser(prog='adbkit screenshot')
        screen.add_argument('destination', nargs='?', type=Path)
        screen.add_argument('--max-edge', type=int)
        screen.add_argument('--format', choices=('png', 'jpeg'), default='png')
        options = screen.parse_args(args.command[1:])
        if options.max_edge is not None and not 1 <= options.max_edge <= 16384:
            screen.error('--max-edge must be between 1 and 16384 pixels')
        label = screenshot_label(selected, args.device, logical_serial)
        extension = 'jpg' if options.format == 'jpeg' else 'png'
        stem = f'android-screen-{label}' if label else 'android-screen'
        dest = options.destination or Path(tempfile.gettempdir()) / f'{stem}.{extension}'
        print(json.dumps(screenshot(command, dest, max_edge=options.max_edge, format=options.format),
                         ensure_ascii=False))
        return 0
    # Keep binary stdout binary, including raw `exec-out`; never go through a local shell.
    return command.run(*args.command, timeout=args.timeout, capture=False).returncode


def run(argv=None):
    """Console-script entry point: JSON error on stderr and exit code 1 for expected failures."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        raise SystemExit(main(argv))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        message = ('ADB call timed out; the outcome of a write is unknown. Check the device before retrying.'
                   if isinstance(exc, subprocess.TimeoutExpired) else str(exc))
        print(json.dumps({'status': 'error', 'error': message}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    run()
