"""MCP server exposing the ADB library: devices, wireless ADB, screenshots, UI, media and storage.

Install with ``pip install "android-adb-automation-kit[mcp]"`` and run ``adbkit-mcp``
(stdio transport). Every tool takes an explicit ``serial``: an exact adb serial
from ``phone_devices`` or a registered ``profile:NAME``. Operations on one physical
device are serialised; other devices and tools stay responsive.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any, Literal
from weakref import WeakValueDictionary

try:
    import anyio
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError('adbkit-mcp needs the mcp extra: pip install "android-adb-automation-kit[mcp]"') from exc

from . import media as android_media
from . import registry as device_registry
from . import screen
from . import storage as android_storage
from . import ui as android_ui
from . import wireless as android_wireless
from .resolver import resolve
from .transport import AdbTarget, adb_binary

mcp = FastMCP('android-adb-kit')
adb_locks = WeakValueDictionary()


def command(serial):
    if not serial or serial.startswith('-'):
        raise ValueError('Choose a serial from phone_devices')
    binary = adb_binary()
    if serial.startswith('profile:'):
        target = resolve(serial, binary=binary)
        return AdbTarget.from_profile(binary, target)
    return AdbTarget(serial, binary=binary)


async def adb_work(serial, operation):
    """Run ``operation(target)`` in a worker thread, one operation per physical device at a time."""
    if serial.startswith('profile:'):
        def registered_hardware():
            return device_registry.lookup(device_registry.load(), serial)[1]['hardware_serial']

        hardware = await anyio.to_thread.run_sync(registered_hardware)

        def run():
            adb = command(serial)
            if adb.hardware_serial != hardware:
                raise RuntimeError('The device registry changed while waiting; choose the device again.')
            return operation(adb)
    else:
        def pin_serial():
            adb = command(serial)
            for row in android_wireless.transports(adb.binary):
                if row['serial'] == serial and row['state'] == 'device':
                    adb.transport_id = row.get('transport_id')
                    return adb, adb.identity()
            raise RuntimeError('The ADB target is not online; check it with phone_devices.')

        adb, hardware = await anyio.to_thread.run_sync(pin_serial)

        def run():
            if adb.transport_id is not None:
                return operation(adb)
            # Older adb without transport ids: keep the exact serial but re-check identity after waiting.
            current = command(serial)
            if current.identity() != hardware:
                raise RuntimeError('The ADB identity changed while waiting; choose the device again.')
            return operation(current)

    lock = adb_locks.get(hardware)
    if lock is None:
        lock = adb_locks[hardware] = anyio.Lock()
    async with lock:
        # Release the lock only after the worker thread finished; a cancelled operation is never replayed.
        return await anyio.to_thread.run_sync(run)


def adb_inventory():
    return android_wireless.inventory(adb_binary())


@mcp.tool()
async def phone_devices() -> dict[str, Any]:
    """List phones by verified hardware identity, grouping USB and wireless aliases.

    Never connects or selects a target. Registered profiles are returned as
    profile:NAME; tools accept this stable serial and reconnect only that paired
    phone when necessary. Offline/unauthorized transports remain explicit.
    """
    return await anyio.to_thread.run_sync(adb_inventory)


def read_devices_status():
    profiles = device_registry.load()
    error = None
    try:
        groups = adb_inventory()['devices']
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        groups = []
        error = 'Cannot read online ADB devices'
    devices = []
    for name, profile in profiles.items():
        expected = profile['adb']
        candidates = {profile['hardware_serial'], expected.get('usb'), expected.get('last_endpoint')}
        if service := expected.get('service'):
            candidates.add(f'{service}._adb-tls-connect._tcp')
        verified = [group for group in groups if name in group['profiles']]
        unverified = [row for group in groups if group['hardware_serial'] is None
                      for row in group['transports'] if row['serial'] in candidates]
        state = 'unknown' if error else 'offline'
        if verified:
            state = 'device'
        elif unverified:
            state = 'unverified'
        devices.append({'device': name, 'kind': profile['kind'], 'model': profile['model'],
                        'adb': {'state': state, 'verified': verified, 'unverified': unverified}})
    return {'devices': devices, 'adb_unregistered': [group for group in groups if not group['profiles']],
            'adb_error': error}


@mcp.tool()
async def devices_status() -> dict[str, Any]:
    """Read registered devices and their current ADB availability without reconnecting."""
    return await anyio.to_thread.run_sync(read_devices_status)


@mcp.tool()
async def phone_wireless(operation: Literal['discover', 'resolve', 'connect', 'remember'],
                         device: str | None = None, endpoint: str | None = None,
                         name: str | None = None, serial: str | None = None) -> dict[str, Any]:
    """Official TLS wireless ADB for registered devices.

    discover lists mDNS wireless-debugging services. resolve (read-only) and
    connect take a registered device name; connect may reconnect that same phone
    via mDNS, its last endpoint or an explicit endpoint IP:port, and always
    verifies ro.serialno first. remember binds name to the connected serial.
    Pairing needs the six-digit code and is done with the CLI (`adbkit wireless pair`).
    """
    def run():
        binary = adb_binary()
        if operation == 'discover':
            return {'services': android_wireless.discover(binary)}
        if operation == 'remember':
            if not name or not serial:
                raise ValueError('remember needs name and serial')
            return android_wireless.remember(binary, name, serial)
        if not device:
            raise ValueError(f'{operation} needs a registered device name')
        return android_wireless.resolve(binary, device, connect=operation == 'connect', address=endpoint,
                                        require_pin=True)

    return await anyio.to_thread.run_sync(run)


@mcp.tool()
async def phone_screenshot(serial: str, destination: str, max_edge: int | None = None,
                           format: Literal['png', 'jpeg'] = 'png') -> dict[str, Any]:
    """Save a screenshot of the device to a local path with one binary ADB call.

    The PNG is validated before it replaces destination. max_edge and jpeg need Pillow.
    Returns the path, size and dimensions; read the file to look at it.
    """
    def run(adb):
        return screen.screenshot(adb, Path(destination), max_edge=max_edge, format=format)

    return await adb_work(serial, run)


@mcp.tool()
async def phone_ui(serial: str, package: str) -> dict[str, Any]:
    """Fresh UI snapshot limited to one package: text, content-desc, resource-id, bounds and state.

    Input and password field contents are redacted. Fails if the package is not on screen.
    """
    def run(adb):
        return {'package': package, 'nodes': android_ui.snapshot(adb, package)}

    return await adb_work(serial, run)


@mcp.tool()
async def phone_ui_tap(serial: str, package: str, text: str | None = None, desc: str | None = None,
                       resource_id: str | None = None) -> dict[str, Any]:
    """Take a fresh snapshot of package and tap the single enabled element matching all given selectors.

    Selectors are exact (text, content-desc, resource-id). Zero or several matches tap nothing.
    """
    def run(adb):
        return android_ui.tap(adb, package, text=text, desc=desc, resource_id=resource_id)

    return await adb_work(serial, run)


@mcp.tool()
async def phone_media_list(serial: str, kind: Literal['images', 'recordings', 'videos', 'files'], since: str,
                           until: str, directories: list[str] | None = None,
                           timezone: str | None = None, manifest_path: str | None = None,
                           recursive: bool = False) -> dict[str, Any]:
    """List shared-storage photos/videos/recordings/files in an explicit time window (until exclusive).

    Reads file metadata only. Defaults: DCIM/Camera for images and videos,
    /sdcard/Recordings for recordings; kind=files needs directories. The phone
    time zone is used unless given. With manifest_path the full inventory is saved
    and a summary returned; without it, more than 200 records is refused.
    recursive=true includes sub-folders and keeps their layout when pulled.
    """
    def run(adb):
        result = android_media.inventory(adb, serial, kind, since, until, directories, timezone, recursive)
        if manifest_path:
            target = Path(manifest_path).expanduser().absolute()
            android_media.write_json(target, result)
            return {'manifest_path': str(target), **android_media.summarize(result)}
        if len(result['records']) > android_media.INLINE_LIMIT:
            raise ValueError(f"{len(result['records'])} records; pass manifest_path to save them and get a summary")
        return result

    return await adb_work(serial, run)


@mcp.tool()
async def phone_media_pull(serial: str, manifest_path: str, ids: list[str], destination: str) -> dict[str, Any]:
    """Copy explicitly selected original files to a local directory.

    Pass ids from phone_media_list, or ['all'] only after reviewing that inventory.
    Verifies source SHA-256 before/after and the local read-back; never overwrites
    colliding files; phone originals are unchanged. Returns per-file receipts.
    """
    def run(adb):
        manifest = json.loads(Path(manifest_path).expanduser().read_text(encoding='utf-8'))
        return android_media.pull(adb, serial, manifest, ','.join(ids), destination)

    return await adb_work(serial, run)


@mcp.tool()
async def phone_media_preview(serial: str, manifest_path: str, ids: list[str], destination: str,
                              columns: int = 6, per_sheet: int = 36) -> dict[str, Any]:
    """Pull selected images (verified like phone_media_pull) and build numbered contact sheets.

    Originals land in destination/originals, sheets in destination/sheets, plus an
    index JSON mapping each sheet cell number to a manifest id. Needs Pillow.
    """
    def run(adb):
        manifest = json.loads(Path(manifest_path).expanduser().read_text(encoding='utf-8'))
        return android_media.preview(adb, serial, manifest, ','.join(ids), destination, columns, per_sheet)

    return await adb_work(serial, run)


@mcp.tool()
async def phone_storage(serial: str, operation: Literal['report', 'junk_scan', 'junk_apply', 'clear_cache', 'uninstall',
                                                        'delete_plan', 'delete_apply', 'trash_purge'],
                        report_path: str | None = None, receipts: list[str] | None = None,
                        plan_id: str | None = None, approved: bool = False,
                        packages: list[str] | None = None, exclude: list[str] | None = None,
                        categories: list[str] | None = None) -> dict[str, Any]:
    """Storage report and user-approved cleanup.

    report (read-only, needs report_path): free space, per-app apk/data/cache, big
    shared folders and files, and big third-party apps unused for 30+ days.
    junk_scan (needs report_path): stale installers, thumbnails, logs/temp and app
    external caches (safe classes) plus installer files and offline video caches
    (review items). junk_apply: report_path of that scan + categories +
    approved=true; rescans and deletes only categories whose plan_id is unchanged.
    clear_cache: per-app `pm clear --cache-only` (>=50MB, or the given packages).
    uninstall: user-named third-party packages; approved=false previews.
    delete_plan / delete_apply: delete phone files archived by phone_media_pull
    (receipts) after re-verifying hashes; trash_purge removes recycle-bin copies
    identical to verified archives. approved=false always previews.
    Protected chat/payment apps and folders (configurable storage policy) are
    never touched; app-private data must be cleaned inside each app.
    """
    def run(adb):
        if operation == 'report':
            if not report_path:
                raise ValueError('report_path is required')
            result = android_storage.report(adb)
            target = Path(report_path).expanduser().absolute()
            android_media.write_json(target, result)
            return {'report_path': str(target), **android_storage.summarize(result)}
        if operation == 'junk_scan':
            if not report_path:
                raise ValueError('report_path is required')
            result = android_storage.junk_scan(adb)
            target = Path(report_path).expanduser().absolute()
            android_media.write_json(target, result)
            return {'scan_path': str(target), **android_storage.junk_summary(result)}
        if operation == 'junk_apply':
            if not report_path or not categories:
                raise ValueError('report_path of the reviewed scan and categories are required')
            reviewed = json.loads(Path(report_path).expanduser().read_text(encoding='utf-8'))
            result = android_storage.junk_apply(adb, categories,
                                                {k: v['plan_id'] for k, v in reviewed['categories'].items()}, approved)
            receipt = Path(report_path).expanduser().absolute().with_name(Path(report_path).stem + '-applied.json')
            android_media.write_json(receipt, result)
            return {'receipt': str(receipt), **{k: result[k] for k in ('deleted', 'failed', 'freed', 'after_available')}}
        if operation == 'clear_cache':
            return android_storage.clear_cache(adb, approved, exclude=tuple(exclude or ()), packages=packages)
        if operation == 'uninstall':
            return android_storage.uninstall(adb, packages or [], approved)
        if operation == 'trash_purge':
            if not receipts:
                raise ValueError('delete receipts are required')
            result = android_storage.trash_purge(adb, receipts, plan_id, approved)
            return {k: v for k, v in result.items() if k != 'records'}
        if not receipts:
            raise ValueError('receipts from phone_media_pull are required')
        if operation == 'delete_plan':
            return android_storage.delete_plan(adb, receipts)
        if not plan_id:
            raise ValueError('plan_id from delete_plan is required')
        result = android_storage.delete_apply(adb, receipts, plan_id, approved)
        return {k: result[k] for k in ('receipt', 'deleted', 'moved_to_gallery_trash', 'freed_bytes', 'plan_id')}

    return await adb_work(serial, run)


def main():
    mcp.run()


if __name__ == '__main__':
    main()
