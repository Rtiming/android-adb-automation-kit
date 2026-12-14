"""ADB process, server address and target selection shared by every capability.

Rules enforced here:

* commands are argv lists, never shell strings, and stdin is closed unless input
  is supplied explicitly;
* only *host* queries (``devices``, ``mdns``, ``connect``, ``version``) are retried,
  and only when the ADB client proves it never reached a server; device commands
  are never replayed because their outcome is unknown;
* a ``transport_id`` pins one physical transport for the lifetime of the ADB server.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Lock
import time
from typing import Protocol

from .registry import valid_identity

__all__ = ['AdbTarget', 'AdbBackend', 'SubprocessBackend', 'adb_binary', 'adb_environment', 'tcp_address',
           'not_sent']


@lru_cache(maxsize=16)
def _adb_version(binary: str) -> tuple[int, ...]:
    try:
        result = subprocess.run([binary, '--version'], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors='replace', timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return ()
    match = re.search(r'^Version (\d+)\.(\d+)\.(\d+)-', result.stdout, re.MULTILINE)
    return tuple(map(int, match.groups())) if result.returncode == 0 and match else ()


def adb_binary() -> str:
    """Locate ``adb``: ``$ADB_BIN``, then ``PATH``, then common SDK locations."""
    if override := os.environ.get('ADB_BIN'):
        return override
    binary = shutil.which('adb') or shutil.which('adb.exe')
    mac = sys.platform == 'darwin'
    if binary and (not mac or _adb_version(os.path.realpath(binary)) != (37, 0, 1)):
        return binary
    executable = 'adb.exe' if os.name == 'nt' else 'adb'
    candidates = []
    for key in ('ANDROID_HOME', 'ANDROID_SDK_ROOT'):
        if root := os.environ.get(key):
            candidates.append(Path(root) / 'platform-tools' / executable)
    if mac:
        system = [Path('/opt/homebrew/bin/adb'), Path('/usr/local/bin/adb')]
        user_sdk = Path.home() / 'Library/Android/sdk/platform-tools/adb'
        if binary:
            # Platform Tools 37.0.1 on macOS has been observed to crash in its mDNS bridge.
            # Prefer another installed copy that is at least 37.0.2; only the client runs here.
            for candidate in dict.fromkeys([*candidates, user_sdk, *system]):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    if _adb_version(os.path.realpath(candidate)) >= (37, 0, 2):
                        return str(candidate)
            return binary
        candidates = [*system, user_sdk, *candidates]
    if os.name == 'nt':
        local = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local'))
        candidates.append(local / 'Android/Sdk/platform-tools/adb.exe')
        matches = sorted((local / 'Microsoft/WinGet/Packages').glob(
            'Google.PlatformTools_*/platform-tools/adb.exe'))
        if len(matches) == 1:
            candidates.extend(matches)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise RuntimeError('adb not found; install Android Platform Tools or set ADB_BIN.')


def adb_environment(server=None, *, pinned=False):
    env = os.environ.copy()
    if sys.platform == 'darwin':
        # Match the default of recent Platform Tools without changing an already running server.
        env.setdefault('ADB_LIBUSB', '0')
    if isinstance(server, tuple):
        env.pop('ADB_SERVER_SOCKET', None)
    elif server is not None:
        env['ADB_SERVER_SOCKET'] = server
    if pinned:
        env.pop('ANDROID_SERIAL', None)
        env.pop('ADB_SERIAL', None)
    return env


def tcp_address(server=None):
    """Return ``(host, port)`` of the ADB server a target talks to."""
    if isinstance(server, tuple):
        return server
    socket = server if server is not None else os.environ.get('ADB_SERVER_SOCKET')
    if socket:
        address = re.fullmatch(r'tcp:(?:(.*):)?(\d+)', socket)
        if address is None:
            raise RuntimeError('A TCP ADB server address is required (ADB_SERVER_SOCKET=tcp:HOST:PORT).')
        return (address[1] or '127.0.0.1').strip('[]'), int(address[2])
    return os.environ.get('ANDROID_ADB_SERVER_ADDRESS', '127.0.0.1'), int(
        os.environ.get('ANDROID_ADB_SERVER_PORT', '5037'))


class AdbBackend(Protocol):
    def run(self, target: AdbTarget, args: tuple[str, ...], *, timeout: float,
            input_data: bytes | str | None, capture: bool, text: bool,
            retry: bool) -> subprocess.CompletedProcess: ...


# Only complete diagnostics from ADB client start-up prove that nothing was sent.
# Ordinary disconnects, server FAIL replies and timeouts leave the outcome unknown.
STARTUP_FAILURE = re.compile(
    r'(?:\* daemon not running(?:; starting now at [^\n]+)?\n'
    r'(?:\* failed to start daemon\n)?adb: (?:cannot connect to daemon|failed to start daemon)'
    r'|(?:\* cannot start server on remote host\n)?'
    r'adb: failed to check server version: cannot connect to daemon at [^\n]+: '
    r'(?:Connection refused|No connection could be made because the target machine actively refused it\.?))'
)


def not_sent(result):
    """True only when ADB failed before contacting a server, so a retry is safe."""
    if result.returncode != 1 or result.stdout or not result.stderr:
        return False
    stderr = result.stderr
    if isinstance(stderr, bytes):
        stderr = stderr.decode('utf-8', errors='replace')
    return STARTUP_FAILURE.fullmatch(stderr.strip().replace('\r\n', '\n')) is not None


class SubprocessBackend:
    def run(self, target, args, *, timeout, input_data, capture, text, retry):
        options = {'input': input_data} if input_data is not None else {'stdin': subprocess.DEVNULL}
        if text:
            options.update(text=True, encoding='utf-8', errors='replace')
        command = [*target.command(), *args]
        env = adb_environment(target.server, pinned=target.transport_id is not None)
        # A transport id is valid only inside the server process that issued it, so a pinned
        # command is never retried against a restarted server. Device shell stderr can contain
        # the same text as a client failure, so device commands are never replayed either.
        host_query = not args or args[:1] in {('devices',), ('mdns',), ('connect',), ('version',)}
        attempts = 3 if retry and capture and host_query and target.transport_id is None else 1
        deadline = time.monotonic() + timeout
        for attempt in range(attempts):
            result = subprocess.run(command, capture_output=capture, timeout=timeout, env=env, **options)
            if attempt == attempts - 1 or not not_sent(result):
                return result
            remaining = deadline - time.monotonic()
            delay = 2 + 2 * attempt
            if remaining <= delay:
                return result
            time.sleep(delay)
            timeout = max(deadline - time.monotonic(), 0.001)
        return result


@dataclass
class AdbTarget:
    """One ADB destination: serial and/or pinned transport id on a given server."""

    serial: str | None = None
    transport_id: int | None = None
    server: tuple[str, int] | str | None = None
    binary: str = field(default_factory=adb_binary)
    hardware_serial: str | None = None
    backend: AdbBackend = field(default_factory=SubprocessBackend, repr=False)
    _identity_lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    def command(self):
        command = [self.binary]
        if isinstance(self.server, tuple):
            host, port = self.server
            command.extend(['-H', host, '-P', str(port)])
        if self.transport_id is not None:
            command.extend(['-t', str(self.transport_id)])
        elif self.serial:
            command.extend(['-s', self.serial])
        return command

    @classmethod
    def from_command(cls, command):
        """Accept an ``AdbTarget`` or an argv prefix such as ``['adb', '-s', 'SERIAL']``."""
        if isinstance(command, cls):
            return command
        binary, *options = command
        flags = dict(zip(options[::2], options[1::2]))
        server = (flags['-H'], int(flags['-P'])) if '-H' in flags else None
        pin = int(flags['-t']) if '-t' in flags else None
        return cls(flags.get('-s'), pin, server, binary=binary)

    @classmethod
    def from_profile(cls, binary, receipt):
        """Build a pinned target from a resolver receipt (see :mod:`android_adb_kit.resolver`)."""
        return cls(receipt['serial'], receipt['transport_id'], binary=binary,
                   hardware_serial=receipt['hardware_serial'])

    def run(self, *args, timeout=120, input_data=None, capture=True, text=False, retry=True):
        return self.backend.run(self, args, timeout=timeout, input_data=input_data, capture=capture,
                                text=text, retry=retry)

    def shell(self, *args, **options):
        return self.run('shell', *args, **options)

    def exec_out(self, *args, **options):
        return self.run('exec-out', *args, **options)

    def pull(self, *args, **options):
        return self.run('pull', *args, **options)

    def push(self, *args, **options):
        return self.run('push', *args, **options)

    def identity(self, timeout=10):
        """Read and cache ``ro.serialno``: the hardware identity shared by USB and wireless aliases."""
        with self._identity_lock:
            if self.hardware_serial is None:
                result = self.shell('getprop', 'ro.serialno', timeout=timeout, text=True)
                value = result.stdout.strip()
                if result.returncode or not valid_identity(value):
                    raise RuntimeError(f'Cannot verify device identity: {self.serial}')
                self.hardware_serial = value
            return self.hardware_serial
