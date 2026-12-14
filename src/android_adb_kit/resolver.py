"""Resolve a registered device name to one transport, bound for a single operation.

Resolution order: online USB serial, online mDNS TLS alias, the last wireless
endpoint, then (only when ``connect=True``) mDNS discovery of the same phone or an
explicit ``address``. Every candidate's ``ro.serialno`` is checked against the
registered hardware serial before it is returned; a different phone at an old IP
is refused, never used.
"""
from __future__ import annotations

import subprocess

from . import registry

MDNS_SUFFIX = '._adb-tls-connect._tcp'


def resolve(name, need='adb', *, binary=None, connect=True, address=None):
    """Return a receipt ``{serial, transport_id, hardware_serial, ...}`` for a registered name."""
    if need not in {'adb', 'any'}:
        raise ValueError(f'Unsupported channel: {need}')
    from .transport import adb_binary
    from .wireless import resolve as resolve_wireless
    return resolve_wireless(binary or adb_binary(), name, connect=connect, address=address, require_pin=True)


def resolve_adb(binary, name, *, connect, address, require_pin, rows, identify, discover, run):
    from .wireless import endpoint, is_wireless

    known = registry.load()
    name, profile = registry.lookup(known, name)
    hw = profile['hardware_serial']
    adb = profile['adb']
    usb = {hw, adb.get('usb')}
    prefix = f'adb-{hw}-'
    service = adb.get('service')
    foreign_endpoints = {
        entry['adb'].get('last_endpoint') for entry in known.values() if entry['hardware_serial'] != hw
    }

    def priority(row):
        serial = row['serial']
        if serial in usb:
            return 0
        if MDNS_SUFFIX in serial:
            return 1
        return 2 if serial == adb.get('last_endpoint') else 3

    def receipt(row, reconnected):
        serial = row['serial']
        return {'status': 'connected', 'device': name, 'hardware_serial': hw, 'serial': serial,
                'transport_id': row.get('transport_id'),
                'transport': 'wireless' if is_wireless(serial) else 'usb', 'reconnected': reconnected}

    online = [row for row in rows(binary) if row['state'] == 'device']
    checked = set()
    missing_pin = False
    for row in sorted(online, key=priority):
        serial = row['serial']
        if MDNS_SUFFIX in serial:
            if not (serial.startswith(prefix) or serial.removesuffix(MDNS_SUFFIX) == service):
                continue
        elif serial not in usb and (not is_wireless(serial) or serial in foreign_endpoints):
            continue
        if require_pin and row.get('transport_id') is None:
            missing_pin = True
            continue
        try:
            actual = identify(binary, row)
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        if actual == hw:
            return receipt(row, False)
        if row.get('transport_id') is not None:
            checked.add((serial, row['transport_id']))
    if not connect:
        if missing_pin:
            raise RuntimeError('ADB did not report a transport_id; please update Platform Tools.')
        raise RuntimeError('The registered device is offline; no other device will be selected.')

    if address:
        candidates = [endpoint(address)]
    else:
        try:
            discovered = discover(binary, service_hint=service, hardware_serial=hw)
        except TypeError:
            discovered = discover(binary)
        candidates = [row['endpoint'] for row in discovered if row['type'] == '_adb-tls-connect._tcp'
                      and (row['service'] == service or row['service'].startswith(prefix))]
        if adb.get('last_endpoint'):
            candidates.append(endpoint(adb['last_endpoint']))
    for target in dict.fromkeys(candidates):
        try:
            run(binary, 'connect', target)
            row = next((row for row in rows(binary) if row['serial'] == target and row['state'] == 'device'), None)
            if row is None or row.get('transport_id') is None:
                if require_pin:
                    missing_pin |= row is not None
                    continue
                row = {'serial': target}
            actual = None if (target, row.get('transport_id')) in checked else identify(binary, row)
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        if actual != hw:
            raise RuntimeError('The endpoint belongs to another device; identity mismatch, no device command was run.')
        registry.merge(name, hw, existing_only=True, adb={'last_endpoint': target})
        return receipt(row, True)
    if missing_pin:
        raise RuntimeError('ADB did not report a transport_id; please update Platform Tools.')
    raise RuntimeError('The registered device is not connected. Enable Wireless debugging on the same network; '
                       'if discovery finds no new port, pass the IP:port shown on the Wireless debugging page. '
                       'If the phone revoked the pairing, re-pair it. The shared ADB server is not restarted and '
                       'device writes are not retried.')
