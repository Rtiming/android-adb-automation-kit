"""Run commands as the Termux app user over ADB (``run-as com.termux``).

Needs a debuggable Termux build (e.g. the GitHub release, not a store build) so
that ``run-as`` works. argv is quoted once for the remote shell, a device-side
``timeout`` bounds the process even if the local ADB client exits, and there is
no foreground terminal, keyboard input, persistent daemon or root.
"""
from __future__ import annotations

import json
from pathlib import Path
import shlex
import sys

from .transport import AdbTarget

PREFIX = "/data/data/com.termux/files/usr"
HOME = "/data/data/com.termux/files/home"
NET_COMMAND = "adbkit-phone-net"


def termux_run(command, argv: list[str], timeout: int, script: bytes | None = None) -> int:
    """Run ``argv`` in Termux; stream ``script`` to its stdin when given. Returns the exit code."""
    if not argv:
        raise ValueError("termux needs a command and arguments; use termux-script for multi-line scripts.")
    remote = ["run-as", "com.termux", "env", f"PATH={PREFIX}/bin:/system/bin",
              f"HOME={HOME}", f"PREFIX={PREFIX}",
              f"{PREFIX}/bin/timeout", "--signal=TERM", "--kill-after=2", str(timeout), *argv]
    result = AdbTarget.from_command(command).shell(
        "-T", shlex.join(remote), timeout=timeout + 5, input_data=script, capture=False)
    if result.returncode == 124:
        print(json.dumps({"status": "timeout",
                          "error": "Phone command timed out; not retried. Check the result before any write."},
                         ensure_ascii=False), file=sys.stderr)
    return result.returncode


def net_source() -> bytes:
    """Source of :mod:`android_adb_kit.net`, streamed to Termux Python by ``adbkit net``.

    Normalised to LF: a Windows checkout may carry CRLF, which the phone side must not see.
    """
    return Path(__file__).with_name("net.py").read_bytes().replace(b"\r\n", b"\n")


# Installs net.py as ~/.local/bin/adbkit-phone-net inside Termux (0700) plus a $PREFIX/bin link.
# Atomic replace; refuses to overwrite files or links it does not own; prints the SHA-256 read back.
NET_INSTALLER = '''import hashlib
import io,json,os,pathlib,sys,tempfile
source=sys.stdin.buffer.read()
destination=pathlib.Path.home()/".local/bin/adbkit-phone-net"
link=pathlib.Path(os.environ["PREFIX"])/"bin/adbkit-phone-net"
if link.exists() or link.is_symlink():
    if not link.is_symlink() or link.resolve()!=destination.resolve():
        raise RuntimeError("existing command is not our managed link")
if destination.is_symlink():
    raise RuntimeError("refusing a symlink tool destination")
if destination.exists() and not destination.read_bytes().startswith(source.splitlines()[0]+b"\\n"+b'"""Small read-only network probes'):
    raise RuntimeError("existing file is not our managed tool")
destination.parent.mkdir(parents=True,exist_ok=True)
fd,name=tempfile.mkstemp(prefix=".phone-net-",dir=destination.parent)
try:
    with os.fdopen(fd,"wb") as output: output.write(source)
    os.chmod(name,0o700)
    os.replace(name,destination)
finally:
    if os.path.exists(name): os.unlink(name)
if not link.is_symlink(): link.symlink_to(destination)
print(json.dumps({"status":"ok","path":str(destination),"command":str(link),"sha256":hashlib.sha256(destination.read_bytes()).hexdigest()}))
'''
