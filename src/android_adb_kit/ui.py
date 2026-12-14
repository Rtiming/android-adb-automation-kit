"""Fresh ADB UI snapshots and exact, package-scoped element taps.

A snapshot is taken with ``uiautomator dump`` into a private temporary file that is
streamed back and deleted in the same device call; the result is accepted only if
an end marker proves the dump and cleanup completed. Text of editable or password
fields is redacted from the returned nodes.
"""
from __future__ import annotations

import argparse
import json
import re
import uuid
import xml.etree.ElementTree as ET

from .transport import AdbTarget

FIELDS = ['text', 'content-desc', 'resource-id', 'bounds', 'class', 'clickable', 'enabled', 'checked', 'selected']
MARKER = b'\nADBKIT_UI_COMPLETE\n'


def run(command, tail):
    result = AdbTarget.from_command(command).run(*tail, timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', errors='replace').strip() or 'ADB UI command failed')
    return result.stdout


def snapshot(command, package):
    """Return the nodes of ``package`` in a fresh UI dump (list of dicts with :data:`FIELDS`)."""
    path = '/data/local/tmp/adbkit-ui-' + uuid.uuid4().hex + '.xml'
    # `shell -T` returns the remote exit code without a TTY, keeping the XML bytes intact.
    script = (
        f"umask 077; trap 'rm -f {path}' EXIT; "
        f"summary=$(uiautomator dump {path}) || exit; "
        'case "$summary" in *"dumped to:"*) ;; *) exit 1;; esac; '
        f"cat {path} && rm -f {path} && printf '\\nADBKIT_UI_COMPLETE\\n'"
    )
    data = run(command, ['shell', '-T', script])
    if not data.endswith(MARKER):
        raise RuntimeError('UI dump did not confirm a fresh snapshot and cleanup')
    try:
        root = ET.fromstring(data[:-len(MARKER)])
    except ET.ParseError:
        raise RuntimeError('UI dump did not return complete XML') from None
    nodes = []
    for node in root.iter('node'):
        item = node.attrib
        if item.get('package') != package:
            continue
        # Input fields may hold credentials; selector results never return their content.
        private = item.get('password') == 'true' or item.get('class', '').endswith(('EditText', 'AutoCompleteTextView'))
        nodes.append({key: (redact(item.get(key, ''), private) if key in {'text', 'content-desc'} else item.get(key, ''))
                      for key in FIELDS})
    if not nodes:
        raise RuntimeError('Requested package is not present in the current UI; no tap performed')
    return nodes


def redact(value, private=False):
    if private:
        return '[private]' if value else ''
    # Some apps (e.g. Flutter) expose a one-time password inside a single accessible label.
    return re.sub(r'((?:一次性密码|永久密码|password|passcode|token|secret)\s*[:：\n]\s*)[^\n]+',
                  r'\1[private]', value, flags=re.I)


def select(nodes, key, value, extra=None):
    """Return the tap point of the single enabled node matching all selectors exactly."""
    selectors = [(key, value), *(extra or [])]
    matches = [node for node in nodes if all(node[k] == v for k, v in selectors) and node['enabled'] == 'true']
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one enabled matching element; found {len(matches)}')
    node = matches[0]
    bounds = re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', node['bounds'])
    if not bounds:
        raise ValueError('Invalid UI bounds')
    left, top, right, bottom = map(int, bounds.groups())
    if right <= left or bottom <= top:
        raise ValueError('Empty UI bounds')
    # Some switch widgets expose the whole row while only the switch at the right end responds.
    x = right - min((right - left) // 4, (bottom - top) // 2) if node['class'].endswith('Switch') else (left + right) // 2
    return x, (top + bottom) // 2


def tap(command, package, *, text=None, desc=None, resource_id=None):
    """Take a fresh snapshot, select exactly one element and tap its centre."""
    pairs = [('text', text), ('content-desc', desc), ('resource-id', resource_id)]
    selected = [(key, value) for key, value in pairs if value is not None]
    if not selected:
        raise ValueError('An exact text, content-desc or resource-id selector is required')
    nodes = snapshot(command, package)
    x, y = select(nodes, *selected[0], extra=selected[1:])
    run(command, ['shell', 'input', 'tap', str(x), str(y)])
    return {'status': 'tapped', 'package': package, 'x': x, 'y': y}


def main(command, argv):
    parser = argparse.ArgumentParser(prog='adbkit', description='Fresh UI dump / tap, limited to one explicit package')
    parser.add_argument('action', choices=['ui', 'ui-tap'])
    parser.add_argument('--package', required=True)
    parser.add_argument('--text')
    parser.add_argument('--desc')
    parser.add_argument('--id')
    args = parser.parse_args(argv)
    if args.action == 'ui':
        print(json.dumps(snapshot(command, args.package), ensure_ascii=False))
        return 0
    if args.text is None and args.desc is None and args.id is None:
        parser.error('ui-tap requires an exact --text, --desc or --id selector; multiple selectors are combined')
    print(json.dumps(tap(command, args.package, text=args.text, desc=args.desc, resource_id=args.id)))
    return 0
