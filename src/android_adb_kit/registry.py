"""Local device registry: friendly names bound to a verified hardware identity.

The registry is a private JSON file (mode 0600 on POSIX). Reads normalise older
records; writes merge the latest on-disk state under an exclusive lock, so
concurrent processes never drop each other's fields.

Default location (override with ``$ADBKIT_DEVICES``):

* Linux/macOS: ``$XDG_CONFIG_HOME/android-adb-kit/devices.json``
  (``~/.config/android-adb-kit/devices.json`` when ``XDG_CONFIG_HOME`` is unset);
* Windows: ``%APPDATA%\\android-adb-kit\\devices.json``.

The file stores names, hardware serials, model and connection hints only. Pairing
codes and ADB keys stay with Platform Tools.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import tempfile

ADB_FIELDS = ('usb', 'service', 'last_endpoint')
APP_DIR = 'android-adb-kit'


def config_dir() -> Path:
    """Per-user configuration directory of this toolkit."""
    if override := os.environ.get('ADBKIT_CONFIG_DIR'):
        return Path(override).expanduser()
    if os.name == 'nt' and os.environ.get('APPDATA'):
        return Path(os.environ['APPDATA']) / APP_DIR
    base = os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    return Path(base).expanduser() / APP_DIR


def profile_path() -> Path:
    """Path of the device registry file."""
    if override := os.environ.get('ADBKIT_DEVICES'):
        return Path(override).expanduser()
    return config_dir() / 'devices.json'


def valid_identity(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_.-]{3,128}', value)) and value.lower() not in {
        'unknown', 'null', 'none', '0123456789abcdef'}


def validate_name(name):
    if not re.fullmatch(r'[a-z0-9-]{1,32}', name):
        raise ValueError('Device names must match [a-z0-9-]{1,32}.')


def normalize(value):
    value = dict(value)
    adb = dict(value.get('adb', {}))
    for key in ADB_FIELDS:
        if key in value:
            adb.setdefault(key, value.pop(key))
    value['adb'] = adb
    value.setdefault('model', '')
    value.setdefault('kind', 'unknown')
    value.setdefault('aliases', [])
    return value


def check_private(file):
    meta = os.fstat(file.fileno())
    if not stat.S_ISREG(meta.st_mode):
        raise ValueError('The device registry and its lock must be regular files.')
    if os.name != 'nt' and (meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o600):
        raise ValueError('The device registry and its lock must be owned by the current user with mode 0600.')


def open_local(path, flags):
    if path.is_symlink():
        raise ValueError('The device registry and its lock must not be symbolic links.')
    return os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0), 0o600)


def load(path=None):
    """Return ``{name: profile}``; an absent file is an empty registry."""
    path = profile_path() if path is None else path
    try:
        fd = open_local(path, os.O_RDONLY)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, encoding='utf-8') as file:
        check_private(file)
        data = json.load(file)
    if not isinstance(data, dict) or data.get('schema_version') not in (1, 2) or not isinstance(data.get('devices'), dict):
        raise ValueError('Invalid device registry format; the file was left untouched, please check it.')
    result = {}
    for name, value in data['devices'].items():
        if not isinstance(value, dict) or not valid_identity(value.get('hardware_serial')):
            raise ValueError(f'Invalid hardware identity in device registry: {name}')
        if not isinstance(value.get('adb', {}), dict):
            raise ValueError(f'Invalid adb settings in device registry: {name}')
        aliases = value.get('aliases', [])
        if not isinstance(aliases, list) or any(not isinstance(alias, str) or not alias for alias in aliases):
            raise ValueError(f'Invalid aliases in device registry: {name}')
        result[name] = normalize(value)
    return result


def lookup(values, name):
    """Find a profile by name, ``profile:name`` or a unique alias."""
    name = name.removeprefix('profile:')
    if name in values:
        return name, values[name]
    matches = [key for key, value in values.items() if name in value['aliases']]
    if len(matches) == 1:
        return matches[0], values[matches[0]]
    if matches:
        raise ValueError(f'Ambiguous device alias: {name}')
    raise ValueError(f'No verified device profile named {name}; register it with `adbkit wireless remember`.')


@contextmanager
def locked(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = open_local(path.with_name(path.name + '.lock'), os.O_RDWR | os.O_CREAT)
    with os.fdopen(fd, 'r+b') as lock:
        check_private(lock)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        # Closing the descriptor releases the lock. The lock file is kept so that
        # concurrent processes never lock different inodes.
        yield


def write(path, values):
    fd, tmp = tempfile.mkstemp(prefix='.devices-', dir=path.parent)
    try:
        if os.name != 'nt':
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump({'schema_version': 2, 'devices': values}, out, ensure_ascii=False, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def merge_fields(previous, update):
    merged = dict(previous)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_fields(merged[key], value)
        else:
            merged[key] = value
    return merged


def check_binding(name, current, hardware_serial):
    if name in current and current[name]['hardware_serial'] != hardware_serial:
        raise ValueError('That name is already bound to another device; choose a new name (no silent rebind).')


def merge(name, hardware_serial, *, existing_only=False, **fields):
    """Create or update one profile; nested dicts are merged, other fields replaced."""
    if not valid_identity(hardware_serial):
        raise ValueError('Invalid hardware serial.')
    path = profile_path()
    with locked(path):
        current = load(path)
        if name not in current:
            if existing_only:
                raise ValueError(f'Device profile was removed: {name}')
            validate_name(name)
        check_binding(name, current, hardware_serial)
        current[name] = normalize(merge_fields(current.get(name, {}),
                                               {**fields, 'hardware_serial': hardware_serial}))
        write(path, current)
    return current[name]


def legacy_view(value):
    """Flatten ``adb.*`` connection hints into the top level (schema v1 shape)."""
    return {**value, **{key: value['adb'][key] for key in ADB_FIELDS if key in value['adb']}}


def save_profiles(values):
    """Import several profiles, merging record by record instead of overwriting the file."""
    path = profile_path()
    with locked(path):
        current = load(path)
        for name, value in values.items():
            hardware = value.get('hardware_serial')
            if not valid_identity(hardware):
                raise ValueError(f'Invalid hardware identity in device registry: {name}')
            if name not in current:
                validate_name(name)
            check_binding(name, current, hardware)
            normalized = normalize(value)
            for key in ('kind', 'model', 'aliases'):
                if key not in value:
                    normalized.pop(key)
            current[name] = normalize(merge_fields(current.get(name, {}), normalized))
        write(path, current)
