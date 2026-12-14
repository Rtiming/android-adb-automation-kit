"""Official TLS wireless ADB, with local profiles bound to a verified hardware identity.

Only connection discovery may retry; a caller's device command is never replayed.
Pairing codes and ADB keys remain owned by ``adb``; this module stores neither.
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import re
import subprocess
import sys

from . import registry
from .registry import profile_path, save_profiles, valid_identity  # noqa: F401  (re-exported)
from .transport import AdbTarget

MDNS_CONNECT = '_adb-tls-connect._tcp'
MDNS_PAIRING = '_adb-tls-pairing._tcp'


def run(binary, *args, timeout=12, input_text=None):
    split = 2 if args and args[0] in {'-s', '-t'} else 0
    adb = AdbTarget.from_command([binary, *args[:split]])
    result = adb.run(*args[split:], timeout=timeout, input_data=input_text, text=True,
                     retry=args[:1] != ('pair',))
    if result.returncode:
        # Pairing output must never echo the supplied code in an error.
        message = ('ADB pairing failed; keep the pairing dialog open and get a fresh code.' if args[:1] == ('pair',)
                   else result.stderr.strip() or result.stdout.strip() or 'ADB connection query failed')
        raise RuntimeError(message)
    return result.stdout


def profiles():
    return {name: registry.legacy_view(value) for name, value in registry.load().items()}


def endpoint(value):
    """Validate and normalise ``IP:port`` (IPv6 as ``[addr]:port``); host names are rejected."""
    try:
        host, port = value.rsplit(':', 1)
        address = ipaddress.ip_address(host.strip('[]'))
        if not 1 <= int(port) <= 65535 or address.is_unspecified or address.is_multicast:
            raise ValueError()
        if address.version == 6 and not host.startswith('['):
            raise ValueError()
        return f'[{address}]:{int(port)}' if address.version == 6 else f'{address}:{int(port)}'
    except (ValueError, AttributeError):
        raise ValueError('Pass the IP:port shown on the Wireless debugging page; use [address]:port for IPv6.') from None


def is_wireless(serial):
    return ':' in serial or '.' + MDNS_CONNECT in serial


def transports(binary):
    """Parse ``adb devices -l`` into rows with serial, state, details and transport_id."""
    rows = []
    for line in run(binary, 'devices', '-l').splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] == 'List' or fields[0].startswith('*'):
            continue
        row = {'serial': fields[0], 'state': fields[1], 'details': ' '.join(fields[2:])}
        for field in fields[2:]:
            if re.fullmatch(r'transport_id:[1-9][0-9]*', field):
                row['transport_id'] = int(field.split(':', 1)[1])
                break
        rows.append(row)
    return rows


def identity(binary, serial, transport_id=None):
    return AdbTarget(serial, transport_id, binary=binary).identity(timeout=5)


def canonical_online(binary, serials, explicit=''):
    """Group online serials by hardware identity without connecting anything.

    USB serials keep their own identity; only wireless aliases are queried. An
    explicitly chosen transport stays selected within its physical group.
    """
    groups = {}
    for serial in serials:
        hw = serial
        if is_wireless(serial):
            try:
                hw = identity(binary, serial)
            except (RuntimeError, subprocess.TimeoutExpired):
                hw = serial  # Unknown aliases cannot be deduplicated safely.
        groups.setdefault(hw, []).append(serial)
    rows = []
    for hw, aliases in groups.items():
        aliases.sort(key=lambda s: (is_wireless(s), '.' + MDNS_CONNECT not in s, s))
        selected = explicit if explicit in aliases else aliases[0]
        rows.append({'serial': selected, 'hardware_serial': hw})
    return rows


def inventory(binary):
    """List devices grouped by hardware identity, with USB preferred and profile names attached."""
    groups = {}
    for row in transports(binary):
        hw = None
        if row['state'] == 'device' and not row['serial'].startswith('emulator-'):
            try:
                hw = row_identity(binary, row)
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
        key = ('hardware', hw) if hw else ('transport', row['serial'])
        if key not in groups:
            groups[key] = {'serial': row['serial'], 'hardware_serial': hw, 'state': row['state'],
                           'transports': [], 'profiles': []}
        groups[key]['transports'].append(row)
    known = profiles()
    for group in groups.values():
        group['transports'].sort(key=lambda r: (is_wireless(r['serial']),
                                                '.' + MDNS_CONNECT not in r['serial'], r['serial']))
        group['serial'] = group['transports'][0]['serial']
        group['profiles'] = sorted(name for name, value in known.items()
                                   if value['hardware_serial'] == group['hardware_serial'])
        if group['profiles']:
            group['serial'] = 'profile:' + group['profiles'][0]
    return {'devices': list(groups.values())}


def parse_bonjour_browse(output):
    """Parse macOS ``dns-sd -B`` output into advertised ADB TLS service instance names."""
    services = []
    for line in output.splitlines():
        if ' Add ' not in line:
            continue
        fields = line.split()
        if fields and fields[-1].startswith('adb-'):
            services.append(fields[-1])
    return list(dict.fromkeys(services))


def parse_bonjour_lookup(output):
    """Parse macOS ``dns-sd -L`` output into ``(host, port)``."""
    match = re.search(r'can be reached at\s+([^\s:]+):(\d+)', output)
    if not match:
        return None
    port = int(match.group(2))
    return (match.group(1), port) if 1 <= port <= 65535 else None


def parse_bonjour_ipv4(output):
    """Parse macOS ``dns-sd -G v4`` output into the first usable LAN IPv4 address."""
    for line in output.splitlines():
        if ' Add ' not in line:
            continue
        match = re.search(r'\b(\d{1,3}(?:\.\d{1,3}){3})\b', line)
        if not match:
            continue
        ip = match.group(1)
        if ip.startswith(('127.', '169.254.', '0.')):
            continue
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.version == 4 and not addr.is_multicast:
            return str(addr)
    return None


def _run_dns_sd(args, *, duration=1.5):
    """Run macOS ``dns-sd`` briefly, then stop it and return what it printed."""
    if sys.platform != 'darwin':
        return ''
    try:
        proc = subprocess.Popen(
            ['dns-sd', *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
    except OSError:
        return ''
    try:
        out, _ = proc.communicate(timeout=duration)
        return out or ''
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=0.8)
            return out or ''
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
            return out or ''


def discover_bonjour(*, service_hint=None, hardware_serial=None, duration=1.5):
    """Complement ADB mDNS on macOS with native Bonjour; identity is still checked through ADB."""
    if sys.platform != 'darwin':
        return []
    candidates = []
    if service_hint:
        candidates.append(service_hint.removesuffix('.' + MDNS_CONNECT))
    else:
        browsed = parse_bonjour_browse(_run_dns_sd(['-B', MDNS_CONNECT, 'local.'], duration=duration))
        if hardware_serial:
            prefix = f'adb-{hardware_serial}-'
            browsed = [item for item in browsed if item.startswith(prefix)]
        candidates.extend(browsed)
    found = []
    for instance in dict.fromkeys(candidates):
        lookup = parse_bonjour_lookup(_run_dns_sd(['-L', instance, MDNS_CONNECT, 'local.'], duration=duration))
        if not lookup:
            continue
        host, port = lookup
        ip = parse_bonjour_ipv4(_run_dns_sd(['-G', 'v4', host], duration=duration))
        if not ip:
            continue
        try:
            address = endpoint(f'{ip}:{port}')
        except ValueError:
            continue
        found.append({'service': instance, 'type': MDNS_CONNECT, 'endpoint': address, 'source': 'bonjour'})
    return found


def discover(binary, *, include_bonjour=True, service_hint=None, hardware_serial=None):
    """List ``_adb-tls-connect`` and ``_adb-tls-pairing`` services seen by ADB (plus Bonjour on macOS)."""
    found = []
    for line in run(binary, 'mdns', 'services').splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[1].rstrip('.') not in {MDNS_CONNECT, MDNS_PAIRING}:
            continue
        try:
            address = endpoint(fields[2])
        except ValueError:
            continue
        found.append({'service': fields[0].removesuffix('.' + MDNS_CONNECT),
                      'type': fields[1].rstrip('.'), 'endpoint': address})
    # ADB's built-in mDNS occasionally misses services on macOS; fall back to native Bonjour
    # when the wanted connect service is absent from the ADB result.
    prefix = f'adb-{hardware_serial}-' if hardware_serial else None
    if service_hint or prefix:
        target_found = any(
            row['type'] == MDNS_CONNECT
            and ((service_hint and row['service'] == service_hint) or (prefix and row['service'].startswith(prefix)))
            for row in found
        )
    else:
        target_found = any(row['type'] == MDNS_CONNECT for row in found)
    if include_bonjour and sys.platform == 'darwin' and not target_found:
        bonjour_rows = discover_bonjour(service_hint=service_hint, hardware_serial=hardware_serial)
        if not bonjour_rows and service_hint and hardware_serial:
            bonjour_rows = discover_bonjour(hardware_serial=hardware_serial)
        seen = {(row['service'], row['type'], row['endpoint']) for row in found}
        for row in bonjour_rows:
            key = (row['service'], row['type'], row['endpoint'])
            if key not in seen:
                found.append(row)
                seen.add(key)
    return found


def row_identity(binary, row):
    pin = row.get('transport_id')
    if pin is not None:
        return identity(binary, row['serial'], pin)
    return identity(binary, row['serial'])


def remember(binary, name, serial):
    """Bind ``name`` to the hardware identity of a currently connected physical device."""
    registry.validate_name(name)
    if not serial or serial.startswith('-') or serial.startswith('emulator-'):
        raise ValueError('A connected physical device serial is required.')
    rows = [row for row in transports(binary) if row['state'] == 'device']
    selected = next((row for row in rows if row['serial'] == serial), None)
    if selected is None:
        raise RuntimeError('That device is offline; reconnect it and register again.')
    hw = row_identity(binary, selected)
    registry.check_binding(name, registry.load(), hw)
    pin = selected.get('transport_id')
    selector = ('-t', str(pin)) if pin is not None else ('-s', serial)
    model = run(binary, *selector, 'shell', 'getprop', 'ro.product.model', timeout=5).strip()
    adb = {}
    if ':' in serial:
        adb['last_endpoint'] = endpoint(serial)
    elif is_wireless(serial):
        adb['service'] = serial.removesuffix('.' + MDNS_CONNECT)
    else:
        adb['usb'] = serial
    for row in rows:
        alias = row['serial']
        if alias.startswith(f'adb-{hw}-') and '.' + MDNS_CONNECT in alias:
            if row is selected or row_identity(binary, row) == hw:
                adb['service'] = alias.removesuffix('.' + MDNS_CONNECT)
                break
    value = registry.merge(name, hw, model=model, adb=adb)
    return {'status': 'remembered', 'device': name, **registry.legacy_view(value), 'config': str(profile_path())}


def resolve(binary, name, *, connect=True, address=None, require_pin=False):
    from .resolver import resolve_adb
    return resolve_adb(binary, name, connect=connect, address=address, require_pin=require_pin,
                       rows=transports, identify=row_identity, discover=discover, run=run)


def pair(binary, address, code):
    """Pair with a phone's pairing endpoint; the six-digit code is sent on stdin only."""
    target = endpoint(address)
    if not re.fullmatch(r'\d{6}', code):
        raise ValueError('The pairing code must be six digits; it is never stored.')
    reply = run(binary, 'pair', target, input_text=code + '\n', timeout=30)
    if 'Successfully paired' not in reply:
        raise RuntimeError('Pairing was not confirmed; check the pairing dialog on the phone.')
    return {'status': 'paired',
            'next': 'Connect with the port shown on the Wireless debugging page, then `wireless remember` it.'}


def main(args, binary):
    parser = argparse.ArgumentParser(prog='adbkit wireless')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('devices', help='list devices grouped by hardware identity')
    sub.add_parser('discover', help='list mDNS wireless-debugging services')
    reg = sub.add_parser('remember', help='bind a name to a connected device')
    reg.add_argument('--name', required=True)
    reg.add_argument('--serial', required=True)
    conn = sub.add_parser('connect', help='resolve a registered name, reconnecting if needed')
    conn.add_argument('--device', required=True)
    conn.add_argument('--endpoint', help='explicit IP:port from the Wireless debugging page')
    output = conn.add_mutually_exclusive_group()
    output.add_argument('--serial-only', action='store_true')
    output.add_argument('--target-fields', action='store_true', help='print "serial<TAB>transport_id"')
    check = sub.add_parser('resolve', help='read-only check of a registered name (never connects)')
    check.add_argument('--device', required=True)
    check.add_argument('--serial-only', action='store_true')
    pairing = sub.add_parser('pair', help='pair with a phone using its six-digit code')
    pairing.add_argument('--endpoint', required=True)
    pairing.add_argument('--code-stdin', action='store_true', help='read the code from stdin instead of a prompt')
    parsed = parser.parse_args(args)
    if parsed.action == 'devices':
        result = inventory(binary)
    elif parsed.action == 'discover':
        result = {'services': discover(binary)}
    elif parsed.action == 'remember':
        result = remember(binary, parsed.name, parsed.serial)
    elif parsed.action in {'connect', 'resolve'}:
        result = resolve(binary, parsed.device, connect=parsed.action == 'connect',
                         address=getattr(parsed, 'endpoint', None),
                         require_pin=getattr(parsed, 'target_fields', False))
        if getattr(parsed, 'target_fields', False):
            print(result['serial'], result['transport_id'], sep='\t')
            return 0
        if getattr(parsed, 'serial_only', False):
            print(result['serial'])
            return 0
    else:
        endpoint(parsed.endpoint)  # validate before asking for the code
        code = sys.stdin.readline().strip() if parsed.code_stdin else getpass.getpass('Six-digit pairing code: ')
        result = pair(binary, parsed.endpoint, code)
    print(json.dumps(result, ensure_ascii=False))
    return 0
