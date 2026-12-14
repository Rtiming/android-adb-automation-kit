"""Phone storage report and user-approved cleanup.

Every destructive operation is two-step: a preview (or scan) returns a ``plan_id``
and nothing changes; the apply step recomputes the plan, refuses if it changed,
and needs explicit approval. Protected apps and folders (chat and payment apps by
default, see :class:`StoragePolicy`) are never cleared, uninstalled or deleted.
App-private data under ``Android/data`` must be cleaned inside the app itself.

The protection policy is configurable: put a JSON file at
``<config dir>/storage-policy.json`` or point ``$ADBKIT_STORAGE_POLICY`` at one.
Each field of :class:`StoragePolicy` can be replaced (``"field": ...``) or
extended (``"extra_field": ...``); regex fields are extended by alternation.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tempfile
from zoneinfo import ZoneInfo

from . import media
from .registry import config_dir
from .transport import AdbTarget

GiB = 1 << 30
SHARED_DIRS = ['/sdcard/*', '/sdcard/Android/data/*', '/sdcard/Android/media/*', '/sdcard/DCIM/*',
               '/sdcard/Download/*', '/sdcard/MIUI/*', '/sdcard/Pictures/*', '/sdcard/Movies/*',
               '/sdcard/DCIM/.globalTrash']
# Files under these roots belong to an app's own index; deleting them directly breaks the app's records.
APP_PRIVATE = ('/sdcard/Android/data', '/sdcard/Android/obb', '/storage/emulated/0/Android/data',
               '/storage/emulated/0/Android/obb')
# Xiaomi/HyperOS gallery recycle bin ("Recently deleted"); other vendors use other locations.
GALLERY_TRASH = '/sdcard/DCIM/.globalTrash'
HINTS = [  # (path prefix, suggested channel, note); first match wins
    (GALLERY_TRASH, 'in-app', 'Gallery "Recently deleted" (Xiaomi/HyperOS example): empty it inside the gallery app'),
    ('/sdcard/DCIM', 'archive-delete', 'Photos and videos: media-pull to an archive, then delete by receipt'),
    ('/sdcard/Download', 'archive-delete', 'Downloads: archive a folder with kind=files, then delete by receipt'),
    ('/sdcard/Pictures', 'archive-delete', 'Saved pictures: archive, then delete by receipt'),
    ('/sdcard/Movies', 'archive-delete', 'Videos: archive, then delete by receipt'),
    ('/sdcard/MIUI', 'review', 'Vendor system folder (Xiaomi example): recordings, gallery cache; review item by item'),
    ('/sdcard/Android/data', 'in-app', 'App-owned folder: clean it in the app (storage / offline cache settings)'),
]

# --- protection policy -----------------------------------------------------------------------------

# Chat apps whose data users rarely want touched: WeChat/QQ family, WhatsApp, Telegram, Signal.
CHAT_PACKAGES = ('com.tencent.mm', 'com.tencent.mobileqq', 'com.tencent.androidqqmail', 'com.tencent.mp',
                 'com.tencent.wework', 'com.tencent.tim', 'com.whatsapp', 'com.whatsapp.w4b',
                 'org.telegram.messenger', 'org.thoughtcrime.securesms')
# Payment, banking, brokerage, tax and wallet apps; package names often lack "bank", hence the long list.
PAYMENT_REGEX = (r'(alipay|bank|unionpay|wallet|\.pay\b|payment|paypal|mipay|icbc|\.ccb|\.abc\b|\.boc\b|cmbchina|'
                 r'^cmb\.|chinamworld|psbc|jrapp|pingan|tdx|stock|futu|hexin|eastmoney|licai|chinatax|'
                 r'gov\.tax|securit)')
# Apps this toolkit itself relies on (`adbkit termux`, `adbkit net`); never uninstalled by it.
TOOLKIT_PACKAGES = ('com.termux', 'com.termux.api')
# Folder names on shared storage that belong to chat apps or a vendor private album.
CHAT_DIR_NAMES = ('com.tencent.mm', 'com.tencent.mobileqq', 'com.tencent.androidqqmail', 'com.tencent.mp',
                  'com.tencent.wework', 'com.tencent.tim', 'Tencent', 'tencent', 'MicroMsg', 'WeiXin', 'Weixin',
                  'QQ', 'com.whatsapp', 'WhatsApp', 'org.telegram.messenger', 'Telegram',
                  'org.thoughtcrime.securesms')
# Personal media that junk scans never look into (camera, recordings, gallery trash).
PERSONAL_PREFIXES = (GALLERY_TRASH, '/sdcard/DCIM/Camera', '/sdcard/Recordings',
                     '/sdcard/MIUI/sound_recorder', '/sdcard/Android/data/com.android.soundrecorder')
# Vendor private albums excluded from every listing (Xiaomi example).
PRIVATE_ALBUMS = ('*/MIUI/Gallery/cloud/secretAlbum',)


@dataclass(frozen=True)
class StoragePolicy:
    protected_packages: tuple = CHAT_PACKAGES
    protected_package_regex: str = PAYMENT_REGEX
    uninstall_guard: tuple = TOOLKIT_PACKAGES
    protected_dir_names: tuple = CHAT_DIR_NAMES + ('secretAlbum',)
    protected_prefixes: tuple = PERSONAL_PREFIXES
    private_albums: tuple = PRIVATE_ALBUMS

    def package_pattern(self):
        return re.compile(self.protected_package_regex, re.I)

    def path_pattern(self):
        names = '|'.join(re.escape(name) for name in self.protected_dir_names)
        return re.compile(rf'/({names})(/|$)')

    def to_json(self):
        return {key: list(value) if isinstance(value, tuple) else value for key, value in asdict(self).items()}


DEFAULT_POLICY = StoragePolicy()


def policy_path():
    if override := os.environ.get('ADBKIT_STORAGE_POLICY'):
        return Path(override).expanduser()
    return config_dir() / 'storage-policy.json'


def parse_policy(data):
    """Build a policy from a JSON object of replacements (``field``) and extensions (``extra_field``)."""
    if not isinstance(data, dict):
        raise ValueError('Storage policy must be a JSON object')
    known = {f.name: f for f in fields(StoragePolicy)}
    values = asdict(DEFAULT_POLICY)
    unknown = sorted(key for key in data if key.removeprefix('extra_') not in known)
    if unknown:
        raise ValueError(f'Unknown storage policy keys: {unknown}')
    for key in known:
        for name, extend in ((key, False), ('extra_' + key, True)):
            if name not in data:
                continue
            value = data[name]
            if key == 'protected_package_regex':
                if not isinstance(value, str) or not value:
                    raise ValueError(f'{name} must be a non-empty regular expression string')
                re.compile(value)
                values[key] = f'(?:{values[key]})|(?:{value})' if extend else value
            else:
                if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
                    raise ValueError(f'{name} must be a list of non-empty strings')
                values[key] = tuple(dict.fromkeys([*values[key], *value])) if extend else tuple(value)
    return StoragePolicy(**values)


@lru_cache(maxsize=8)
def _load_policy(path, mtime_ns):
    return parse_policy(json.loads(Path(path).read_text(encoding='utf-8')))


def current_policy():
    """The effective policy: defaults, overridden by the policy file when one exists."""
    path = policy_path()
    try:
        mtime = path.stat().st_mtime_ns
    except FileNotFoundError:
        if os.environ.get('ADBKIT_STORAGE_POLICY'):
            raise ValueError(f'Storage policy file not found: {path}') from None
        return DEFAULT_POLICY
    return _load_policy(str(path), mtime)


def protected(package, exclude=(), uninstall=False, policy=None):
    policy = policy or current_policy()
    return (package in policy.protected_packages or package in exclude
            or bool(policy.package_pattern().search(package))
            or uninstall and package in policy.uninstall_guard)


def junk_protected(path, policy=None):
    policy = policy or current_policy()
    app = re.match(r'/sdcard/Android/(data|media|obb)/([^/]+)', path)
    return bool(policy.path_pattern().search(path)
                or path.startswith(policy.protected_prefixes)
                or app and protected(app[2], uninstall=True, policy=policy))


# --- report -----------------------------------------------------------------------------------------

SCAN_END = '#SCAN-COMPLETE'


def complete(out, what):
    """A shell cut short by an ADB disconnect returns partial output; require the end marker."""
    body, mark, _ = out.rpartition(SCAN_END)
    if not mark:
        raise RuntimeError(f'{what} incomplete: ADB output ended early; nothing was deleted, scan again')
    return body


def shell(command, script, timeout=300):
    """Return stdout, stderr and exit code; ADB shell v2 keeps the streams apart, so partial denials stay visible."""
    r = AdbTarget.from_command(command).shell(script, timeout=timeout)
    return r.stdout.decode('utf-8', errors='replace'), r.stderr.decode('utf-8', errors='replace'), r.returncode


def parse_df(text):
    lines = [line.split() for line in text.strip().splitlines() if line.strip()]
    if len(lines) < 2 or len(lines[1]) < 4:
        raise ValueError('Unparseable df output')
    total, used, avail = (int(v) * 1024 for v in lines[1][1:4])
    return {'total': total, 'used': used, 'available': avail}


def parse_diskstats(text):
    categories = {}
    for key, value in re.findall(r'^(App Data Size|App Cache Size|App Size|Photos Size|Videos Size|Audio Size|'
                                 r'Downloads Size|System Size|Other Size): (\d+)$', text, re.M):
        categories[key.removesuffix(' Size').lower().replace(' ', '_')] = int(value)
    arrays = {}
    for key in ('Package Names', 'App Sizes', 'App Data Sizes', 'Cache Sizes'):
        match = re.search(r'^' + re.escape(key) + r': (\[.*\])$', text, re.M)
        if not match:
            raise ValueError(f'diskstats missing {key}')
        arrays[key] = json.loads(match[1])
    if len({len(v) for v in arrays.values()}) != 1:
        raise ValueError('diskstats arrays differ in length')
    apps = [{'package': n, 'apk': a, 'data': d, 'cache': c}
            for n, a, d, c in zip(*(arrays[k] for k in ('Package Names', 'App Sizes', 'App Data Sizes', 'Cache Sizes')))]
    apps.sort(key=lambda r: -(r['apk'] + r['data']))
    return categories, apps


def parse_du(text):
    rows = []
    for line in text.splitlines():
        size, _, path = line.partition('\t')
        if path and size.isdigit():
            rows.append({'path': path, 'bytes': int(size) * 1024})
    unique = {r['path']: r for r in rows}
    return sorted(unique.values(), key=lambda r: -r['bytes'])


def parse_large(text):
    """Parse ``stat -c '%s %b %B %Y %n'`` lines; sort by allocated size and flag sparse files."""
    rows = []
    for line in text.splitlines():
        m = re.fullmatch(r'(\d+) (\d+) (\d+) (\d+) (/.+)', line)
        if not m:
            if rows and line:
                rows[-1]['path'] += '\n' + line  # file name containing a line break
                continue
            if line:
                raise ValueError('Unparseable large-file listing')
            continue
        size, allocated = int(m[1]), int(m[2]) * int(m[3])
        rows.append({'path': m[5], 'bytes': size, 'allocated': allocated, 'sparse': allocated < size * 0.9,
                     'mtime': datetime.fromtimestamp(int(m[4]), timezone.utc).isoformat()})
    return sorted(rows, key=lambda r: -r['allocated'])


def hint(path):
    for prefix, channel, note in HINTS:
        if path == prefix or path.startswith(prefix + '/'):
            return {'channel': channel, 'note': note}
    return {'channel': 'review', 'note': 'Check what it is before handling it'}


def parse_standby(text):
    """App Standby section of ``dumpsys usagestats``: ``usedByUser`` is time since last user use."""
    start = text.find('User 0 App Standby States:')
    result = {}
    if start < 0:
        return result
    for line in text[start:].splitlines()[1:]:
        m = re.match(r'\s+package=(\S+) u=0 bucket=\d+ .*?usedByUser=(\S+)', line)
        if not m:
            if line.strip().startswith('package='):
                continue
            break
        result[m[1]] = duration_days(m[2])
    return result


def duration_days(value):
    m = re.fullmatch(r'([+-])(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?:\d+ms)?', value)
    if not m:
        return None
    d, h, mi, sec = (int(x or 0) for x in m.groups()[1:])
    return 0.0 if m[1] == '-' else round(d + h / 24 + mi / 1440 + sec / 86400, 1)


def third_party(command):
    out = media.run(command, 'shell', 'pm list packages -3').decode()
    return {line.removeprefix('package:').strip() for line in out.splitlines() if line.startswith('package:')}


def report(command, top=25, large_mb=200):
    """Read-only storage report: filesystem, per-app sizes, big shared folders and files."""
    policy = current_policy()
    df = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    categories, apps = parse_diskstats(media.run(command, 'shell', 'dumpsys diskstats', timeout=120).decode())
    used = parse_standby(media.run(command, 'shell', 'dumpsys usagestats', timeout=120).decode('utf-8', errors='replace'))
    user_apps = third_party(command)
    for a in apps:
        a['last_used_days'] = used.get(a['package'])
        a['third_party'] = a['package'] in user_apps
    # One du per directory: a single du with overlapping arguments counts nested folders once.
    du = 'for d in ' + ' '.join(SHARED_DIRS) + f'; do du -sk "$d"; done; echo {shlex.quote(SCAN_END)}'
    # /sdcard is a symlink; the trailing slash makes find enter it. Private albums are pruned entirely.
    prune = ' -o '.join(f'-path {shlex.quote(p)}' for p in policy.private_albums) or "-path '/nonexistent'"
    find = (f"find /sdcard/ \\( {prune} \\) -prune -o -type f -size +{int(large_mb)}M "
            f"-exec stat -c '%s %b %B %Y %n' {{}} +; echo {shlex.quote(SCAN_END)}")
    with ThreadPoolExecutor(max_workers=2) as pool:
        (out, err, _), (fout, ferr, _) = pool.map(lambda script: shell(command, script), [du, find])
    dirs = [{**r, **hint(r['path'])} for r in parse_du(complete(out, 'du'))]
    large = [{**r, **hint(r['path'])} for r in parse_large(complete(fout, 'large-file scan'))]
    return {'schema': 1, 'generated_at': datetime.now(timezone.utc).isoformat(), 'filesystem': df,
            'categories': categories, 'app_cache_total': sum(a['cache'] for a in apps), 'apps': apps,
            'shared_dirs': dirs, 'large_files': large, 'large_file_threshold_mb': large_mb,
            'unreadable': {'du': len(err.strip().splitlines()), 'find': len(ferr.strip().splitlines())},
            'note': 'App data/cache come from Android diskstats; last_used_days from app standby history; '
                    'shared dirs from du under the shell uid; private albums are excluded. Report deletes nothing.'}


def unused_apps(apps, min_mb=300, min_days=30):
    rows = [a for a in apps if a.get('third_party') and not protected(a['package'], uninstall=True)
            and a['apk'] + a['data'] + a['cache'] >= min_mb * (1 << 20)
            and (a.get('last_used_days') is None or a['last_used_days'] >= min_days)]
    return sorted(rows, key=lambda a: -(a['apk'] + a['data'] + a['cache']))


def summarize(result, top=12):
    def pick(rows):
        return rows[:top]

    unused = unused_apps(result['apps'])
    return {'filesystem': result['filesystem'], 'categories': result['categories'],
            'app_cache_total': result['app_cache_total'],
            'top_apps': pick([{k: a[k] for k in ('package', 'apk', 'data', 'cache')} for a in result['apps']]),
            'top_cache_apps': pick(sorted(({'package': a['package'], 'cache': a['cache']} for a in result['apps']),
                                          key=lambda a: -a['cache'])),
            'shared_dirs': pick(result['shared_dirs']),
            'large_files': pick([{k: f[k] for k in ('path', 'allocated', 'bytes', 'sparse', 'channel')}
                                 for f in result['large_files']]),
            'large_file_count': len(result['large_files']), 'unreadable': result['unreadable'],
            'unused_apps': [{k: a[k] for k in ('package', 'apk', 'data', 'cache', 'last_used_days')}
                            for a in unused][:top * 2],
            'unused_apps_bytes': sum(a['apk'] + a['data'] + a['cache'] for a in unused)}


# --- cache and uninstall ----------------------------------------------------------------------------

def cache_targets(apps, min_mb=50, exclude=()):
    return [a for a in apps if a['cache'] >= min_mb * (1 << 20) and not protected(a['package'], exclude)]


def clear_cache(command, approved=False, min_mb=50, exclude=(), packages=None, timeout=30):
    """Run ``pm clear --cache-only`` app by app; protected packages are never cleared."""
    _, apps = parse_diskstats(media.run(command, 'shell', 'dumpsys diskstats', timeout=120).decode())
    targets = cache_targets(apps, min_mb, exclude)
    if packages is not None:
        wanted = set(packages)
        blocked = sorted(p for p in wanted if protected(p, exclude))
        if blocked:
            raise ValueError(f'Protected packages cannot be cleared: {blocked}')
        targets = [a for a in apps if a['package'] in wanted]
    plan = {'count': len(targets), 'cache_bytes': sum(a['cache'] for a in targets),
            'packages': [{'package': a['package'], 'cache': a['cache']} for a in targets],
            'protected': sorted({a['package'] for a in apps if protected(a['package'], exclude) and a['cache']})}
    if not approved:
        return {**plan, 'applied': False, 'note': 'Preview only; pass approval to clear these caches'}
    before = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    results, stopped = [], None
    for a in targets:
        argv = ['pm', 'clear', '--cache-only', a['package']]
        # Guard against wiping app data: a command without --cache-only is never sent.
        if argv[2] != '--cache-only' or protected(a['package'], exclude):
            raise AssertionError('refusing to send a non cache-only clear')
        if stopped:
            results.append({'package': a['package'], 'cache_before': a['cache'], 'status': 'not_attempted'})
            continue
        try:
            out, err, rc = shell(command, ' '.join(shlex.quote(x) for x in argv), timeout=timeout)
        except subprocess.TimeoutExpired:
            # Some ROMs (e.g. HyperOS on Android 16) do not return from this command. Stop; the
            # outcome is unknown and is never retried.
            stopped = a['package']
            results.append({'package': a['package'], 'cache_before': a['cache'], 'status': 'timeout_unknown'})
            continue
        results.append({'package': a['package'], 'cache_before': a['cache'],
                        'status': 'ok' if rc == 0 and 'Success' in out else 'failed',
                        'output': (out + err).strip()[-200:]})
    after = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    result = {**plan, 'applied': True, 'results': results, 'before_available': before['available'],
              'after_available': after['available'], 'freed': after['available'] - before['available']}
    if stopped:
        result['note'] = (f'pm clear --cache-only did not return for {stopped}; stopped without retry. '
                          'On this ROM clear caches in Settings > Apps > <app> > Storage instead.')
    return result


def uninstall(command, packages, approved=False, timeout=60):
    """Uninstall user-named third-party apps (with their data, irreversible); protected and system apps refused."""
    if not packages:
        raise ValueError('List the packages to uninstall explicitly')
    user_apps = third_party(command)
    blocked = sorted(p for p in packages if protected(p, uninstall=True))
    if blocked:
        raise ValueError(f'Protected packages cannot be uninstalled: {blocked}')
    missing = sorted(p for p in packages if p not in user_apps)
    if missing:
        raise ValueError(f'Not installed third-party apps (system apps are refused): {missing}')
    _, apps = parse_diskstats(media.run(command, 'shell', 'dumpsys diskstats', timeout=120).decode())
    used = parse_standby(media.run(command, 'shell', 'dumpsys usagestats', timeout=120).decode('utf-8', errors='replace'))
    sizes = {a['package']: a['apk'] + a['data'] + a['cache'] for a in apps}
    plan = [{'package': p, 'bytes': sizes.get(p), 'last_used_days': used.get(p),
             'recently_used': (used.get(p) or 0) < 30 and used.get(p) is not None} for p in packages]
    if not approved:
        return {'applied': False, 'packages': plan, 'bytes': sum(r['bytes'] or 0 for r in plan),
                'note': 'Preview only. Uninstall removes the app and its data; it cannot be undone.'}
    before = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    results, stopped = [], None
    for row in plan:
        if stopped:
            results.append({**row, 'status': 'not_attempted'})
            continue
        try:
            out, err, rc = shell(command, 'pm uninstall ' + shlex.quote(row['package']), timeout=timeout)
        except subprocess.TimeoutExpired:
            stopped = row['package']
            results.append({**row, 'status': 'timeout_unknown'})
            continue
        results.append({**row, 'status': 'uninstalled' if rc == 0 and 'Success' in out else 'failed',
                        'output': (out + err).strip()[-200:]})
    after = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    return {'applied': True, 'results': results, 'freed': after['available'] - before['available'],
            'after_available': after['available'],
            **({'note': f'pm uninstall did not return for {stopped}; stopped without retry'} if stopped else {})}


# --- junk scan ----------------------------------------------------------------------------------------

JUNK_FILES = ['*.apk', '*.apks', '*.xapk', '*.dmg', '*.exe', '*.msi', '*.log', '*.log.[0-9]*', '*.xlog', '*.tmp',
              '*.temp', '*.dmp', '*.hprof', '*.trace', 'bugreport*', '*.part', '*.crdownload', '*.vdat']
JUNK_DIRS = ['.thumbnails', '*.m3u8_contents']
# Categories marked safe=True can be approved as a whole; the others need the items reviewed.
JUNK_CATEGORIES = {
    'stale_installers': (True, 'Installers inside an app folder older than that app\'s last update'),
    'thumbnails': (True, 'Thumbnail cache folders; the system rebuilds them on demand'),
    'logs_temp': (True, 'Logs, temp files, crash dumps and partial downloads (not modified in the last 24 h)'),
    'app_external_cache': (True, 'Each app\'s cache folder on shared storage (Android/data/<pkg>/cache)'),
    'installer_files': (False, 'Phone/desktop installers in Download etc.; confirm they are no longer needed'),
    'online_video_cache': (False, 'Browser offline video caches (m3u8 segments, vdat); names only in the saved scan'),
}
INSTALLER = ('.apk', '.apks', '.xapk', '.dmg', '.exe', '.msi')


def junk_prune(policy=None):
    policy = policy or current_policy()
    return [*policy.private_albums, *(f'*/{name}' for name in policy.protected_dir_names),
            *policy.protected_prefixes]


def junk_find_script(policy=None):
    prune = ' -o '.join(f'-path {shlex.quote(x)}' for x in junk_prune(policy))
    files = ' -o '.join(f'-iname {shlex.quote(x)}' for x in JUNK_FILES)
    dirs = ' -o '.join(f'-name {shlex.quote(x)}' for x in JUNK_DIRS) + " -o -path '/sdcard/Android/data/*/cache'"
    stat = "-exec stat -c '%s %b %B %Y %n' {} +"
    return (f"find /sdcard/ \\( {prune} \\) -prune -o -type f \\( {files} \\) {stat}; echo '#DIRS'; "
            f"find /sdcard/ \\( {prune} \\) -prune -o -type d \\( {dirs} \\) -prune -print | "
            "while read -r d; do printf '%s %s %s\\n' \"$(du -sk \"$d\" | cut -f1)\" \"$(stat -c %Y \"$d\")\" \"$d\"; done; "
            f"echo {shlex.quote(SCAN_END)}")


def update_times(command, packages, zone):
    tz = ZoneInfo(zone)
    result = {}
    for pkg in sorted(packages):
        out = media.run(command, 'shell', f'dumpsys package {shlex.quote(pkg)} | grep -m1 lastUpdateTime').decode()
        m = re.search(r'lastUpdateTime=(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)', out)
        if m:
            result[pkg] = datetime.strptime(m[1], '%Y-%m-%d %H:%M:%S').replace(tzinfo=tz).timestamp()
    return result


def classify_junk(text, installed, updated, now):
    policy = current_policy()
    files_part, _, dirs_part = text.partition('#DIRS')
    items = []
    for row in parse_large(files_part):
        path, mtime = row['path'], datetime.fromisoformat(row['mtime']).timestamp()
        if junk_protected(path, policy):
            continue
        name = path.lower().rsplit('/', 1)[-1]
        app = re.match(r'/sdcard/Android/data/([^/]+)/', path)
        if name.endswith(INSTALLER):
            if app:
                pkg = app[1]
                if pkg in installed and pkg in updated and mtime < updated[pkg]:
                    cat = 'stale_installers'
                else:
                    continue  # installer of the current version, or undecidable: not listed
            else:
                cat = 'installer_files'
        elif name.endswith('.vdat'):
            cat = 'online_video_cache'
        else:
            if now - mtime < 86400:
                continue
            cat = 'logs_temp'
        items.append({'category': cat, 'path': path, 'type': 'file', 'bytes': row['allocated'], 'mtime': int(mtime)})
    for line in dirs_part.splitlines():
        m = re.fullmatch(r'(\d+) (\d+) (/.+)', line.strip())
        if not m or junk_protected(m[3], policy):
            continue
        path = m[3]
        if path.endswith('/.thumbnails'):
            cat = 'thumbnails'
        elif path.endswith('.m3u8_contents'):
            cat = 'online_video_cache'
        elif re.fullmatch(r'/sdcard/Android/data/[^/]+/cache', path):
            cat = 'app_external_cache'
        else:
            continue  # a deeper folder named "cache" inside an app is not necessarily a cache
        items.append({'category': cat, 'path': path, 'type': 'dir', 'bytes': int(m[1]) * 1024, 'mtime': int(m[2])})
    return items


def junk_plan_id(rows):
    return hashlib.sha256(json.dumps(sorted((r['path'], r['bytes'], r['mtime']) for r in rows)).encode()).hexdigest()[:16]


def junk_scan(command):
    """Read-only scan for junk by category; each category gets a ``plan_id`` for later approval."""
    zone = media.run(command, 'shell', 'getprop persist.sys.timezone').decode().strip() or 'UTC'
    out, err, _ = shell(command, junk_find_script(), timeout=600)
    out = complete(out, 'junk scan')
    pkgs = {line.removeprefix('package:').strip()
            for line in media.run(command, 'shell', 'pm list packages').decode().splitlines()}
    apk_pkgs = set(re.findall(r'/sdcard/Android/data/([^/]+)/[^\n]*\.x?apks?\n', out, re.I)) & pkgs
    items = classify_junk(out, pkgs, update_times(command, apk_pkgs, zone), datetime.now(timezone.utc).timestamp())
    categories = {}
    for name, (safe, note) in JUNK_CATEGORIES.items():
        rows = sorted((i for i in items if i['category'] == name), key=lambda i: -i['bytes'])
        categories[name] = {'safe': safe, 'note': note, 'count': len(rows), 'bytes': sum(r['bytes'] for r in rows),
                            'plan_id': junk_plan_id(rows), 'items': rows}
    return {'schema': 1, 'generated_at': datetime.now(timezone.utc).isoformat(),
            'hardware_serial': media.device_serial(command),
            'categories': categories, 'unreadable': len(err.strip().splitlines()),
            'note': 'Protected chat/payment apps, private albums, gallery trash, camera and recordings are pruned.'}


def junk_summary(scan, sample=5):
    out = {}
    for name, c in scan['categories'].items():
        entry = {k: c[k] for k in ('safe', 'note', 'count', 'bytes', 'plan_id')}
        if name != 'online_video_cache':  # video cache names may be private; they stay in the saved scan
            entry['top'] = [{'path': i['path'], 'bytes': i['bytes']} for i in c['items'][:sample]]
        out[name] = entry
    return {'categories': out, 'total_safe': sum(c['bytes'] for c in scan['categories'].values() if c['safe'])}


def _delete_script(paths, recursive=False):
    """One shell script that deletes each path and reports GONE/FAIL per item, then the end marker."""
    rm = 'rm -rf --' if recursive else 'rm --'
    return ''.join(f'p={shlex.quote(p)}; {rm} "$p"; if [ -e "$p" ]; then echo "FAIL $p"; '
                   f'else echo "GONE $p"; fi; ' for p in paths) + f'echo {shlex.quote(SCAN_END)}'


def _statuses(out):
    return dict(reversed(line.split(' ', 1)) for line in out.splitlines() if line[:5] in ('GONE ', 'FAIL '))


def junk_apply(command, categories, plan_ids, approved=False):
    """Rescan; delete only categories whose ``plan_id`` still equals the reviewed one."""
    if not approved:
        raise ValueError('Review junk_scan with the user and pass explicit approval')
    unknown = sorted(set(categories) - set(JUNK_CATEGORIES))
    if unknown or not categories:
        raise ValueError(f'Unknown or empty categories: {unknown}')
    scan = junk_scan(command)
    results, freed_before = [], parse_df(media.run(command, 'shell', 'df -k /data').decode())
    for name in categories:
        c = scan['categories'][name]
        if plan_ids.get(name) != c['plan_id']:
            raise ValueError(f'{name} changed since review; scan again and re-approve')
    todo = [(name, i) for name in categories for i in scan['categories'][name]['items'] if not junk_protected(i['path'])]
    for offset in range(0, len(todo), 200):
        batch = todo[offset:offset + 200]
        # One call per batch reports every item; items missing from truncated output are "unknown".
        out, _, _ = shell(command, _delete_script([i['path'] for _, i in batch], recursive=True), timeout=600)
        status = _statuses(out)
        for name, item in batch:
            state = {'GONE': 'deleted', 'FAIL': 'failed'}.get(status.get(item['path']), 'unknown')
            results.append({'category': name, 'path': item['path'], 'bytes': item['bytes'], 'status': state})
    after = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    return {'deleted': sum(r['status'] == 'deleted' for r in results),
            'failed': sum(r['status'] == 'failed' for r in results),
            'unknown': sum(r['status'] == 'unknown' for r in results),
            'freed': after['available'] - freed_before['available'], 'after_available': after['available'],
            'results': results}


# --- delete archived media ----------------------------------------------------------------------------

def temp_roots():
    return {Path(tempfile.gettempdir()).resolve(), Path('/tmp').resolve(), Path('/private/tmp'),
            Path('/var/folders'), Path('/private/var/folders')}


def deletion_set(command, receipts):
    """Read media-pull receipts and verify local copies and phone files; any mismatch rejects the batch."""
    policy = current_policy()
    rows, hardware = [], media.device_serial(command)
    for receipt in receipts:
        data = json.loads(Path(receipt).expanduser().read_text(encoding='utf-8'))
        if data.get('schema') != 1:
            raise ValueError(f'Unsupported receipt: {receipt}')
        if data.get('hardware_serial') not in (None, hardware):
            raise ValueError(f'Receipt is for another phone: {receipt}')
        rows.extend(data['records'])
    if not rows:
        raise ValueError('Receipts contain no records')
    by_path = {}
    for r in rows:
        path = media.remote_path(r['path'])
        if policy.path_pattern().search(path):
            raise ValueError(f'Protected chat-app or private-album file is never deleted by this tool: {path}')
        if path.startswith(APP_PRIVATE):
            raise ValueError(f'App-private file must be cleaned inside its app: {path}')
        local = Path(r['local_path']).resolve()
        if any(local.is_relative_to(t) for t in temp_roots()):
            raise ValueError(f'Local copy is in a temporary directory, not an archive: {local}')
        if not local.is_file() or local.stat().st_size != r['bytes'] or media.local_hash(local) != r['sha256']:
            raise ValueError(f'Local archive copy missing or changed: {local}')
        if by_path.setdefault(path, r)['sha256'] != r['sha256']:
            raise ValueError(f'Conflicting receipts for {path}')
    current = media.hashes(command, list(by_path))
    changed = [p for p, r in by_path.items() if current[p] != r['sha256']]
    if changed:
        raise ValueError(f'Phone files changed since archive: {changed[:5]}')
    plan_id = hashlib.sha256(json.dumps([hardware, sorted((p, r['sha256']) for p, r in by_path.items())]).encode()
                             ).hexdigest()[:16]
    return plan_id, hardware, by_path


def delete_plan(command, receipts):
    plan_id, hardware, rows = deletion_set(command, receipts)
    return {'plan_id': plan_id, 'hardware_serial': hardware, 'count': len(rows),
            'bytes': sum(r['bytes'] for r in rows.values()),
            'files': [{'path': p, 'bytes': r['bytes'], 'local_path': r['local_path']} for p, r in sorted(rows.items())],
            'note': 'Nothing deleted. Some vendors (e.g. HyperOS) move deleted gallery media to a recycle bin that '
                    'frees space only when emptied; local verified copies remain.'}


def trash_names(command):
    out, _, rc = shell(command, f'ls -a {GALLERY_TRASH} 2>/dev/null', timeout=120)
    return {n.lstrip('.') for n in out.splitlines() if n not in ('.', '..')} if rc == 0 else set()


def delete_apply(command, receipts, plan_id, approved=False):
    """Delete archived phone files whose plan is unchanged; each file's hash is checked again first."""
    if not approved:
        raise ValueError('Review delete-plan with the user and pass explicit approval')
    current_id, hardware, rows = deletion_set(command, receipts)
    if current_id != plan_id:
        raise ValueError('Plan changed since review; run delete-plan again')
    trash_before = trash_names(command)
    results, items = [], sorted(rows.items())
    for offset in range(0, len(items), 100):
        batch = items[offset:offset + 100]
        current = media.hashes(command, [p for p, _ in batch])
        keep = [(p, r) for p, r in batch if current[p] == r['sha256']]
        results += [{'path': p, 'status': 'skipped_changed'} for p, r in batch if current[p] != r['sha256']]
        if not keep:
            continue
        out, _, _ = shell(command, _delete_script([p for p, _ in keep]), timeout=600)
        status = _statuses(out)
        for p, r in keep:
            state = {'GONE': 'deleted', 'FAIL': 'failed'}.get(status.get(p), 'unknown')
            results.append({'path': p, 'bytes': r['bytes'], 'sha256': r['sha256'], 'local_path': r['local_path'],
                            'status': state})
    # Xiaomi/HyperOS moves gallery media deleted from the shell into its recycle bin (file name
    # prefixed with one or two dots); space is freed only when the bin is emptied.
    moved = trash_names(command) - trash_before
    for r in results:
        if r['status'] == 'deleted' and PurePosixPath(r['path']).name in moved:
            r['status'] = 'moved_to_gallery_trash'
    out = Path(receipts[0]).expanduser().resolve().parent / f'phone-delete-receipt-{plan_id}.json'
    result = {'schema': 1, 'plan_id': plan_id, 'hardware_serial': hardware,
              'moved_to_gallery_trash': sum(1 for r in results if r['status'] == 'moved_to_gallery_trash'),
              'deleted': sum(1 for r in results if r['status'] == 'deleted'),
              'not_deleted': sum(1 for r in results if r['status'] not in ('deleted', 'moved_to_gallery_trash')),
              'freed_bytes': sum(r['bytes'] for r in results if r['status'] == 'deleted'),
              'records': results, 'receipt': str(out)}
    media.write_json(out, result)
    return result


def trash_matches(command, receipts):
    """Recycle-bin copies whose hash equals a delete receipt and whose local archive still verifies."""
    records = []
    for receipt in receipts:
        data = json.loads(Path(receipt).expanduser().read_text(encoding='utf-8'))
        if data.get('schema') != 1 or 'plan_id' not in data:
            raise ValueError(f'Not a phone delete receipt: {receipt}')
        records += [r for r in data['records'] if r.get('sha256') and r.get('local_path')]
    out, _, rc = shell(command, f'ls -a {GALLERY_TRASH}', timeout=120)
    if rc:
        raise RuntimeError('Cannot list the gallery recycle bin')
    index = {}
    for name in out.splitlines():
        if name not in ('.', '..'):
            index.setdefault(name.lstrip('.'), []).append(f'{GALLERY_TRASH}/{name}')
    wanted = {}
    for r in records:
        local = Path(r['local_path'])
        if not local.is_file() or local.stat().st_size != r['bytes'] or media.local_hash(local) != r['sha256']:
            raise ValueError(f'Archive copy missing or changed: {local}')
        for candidate in index.get(PurePosixPath(r['path']).name, []):
            wanted[candidate] = r
    current = media.hashes(command, list(wanted)) if wanted else {}
    matched = {p: r for p, r in wanted.items() if current[p] == r['sha256']}
    plan_id = hashlib.sha256(json.dumps(sorted((p, r['sha256']) for p, r in matched.items())).encode()).hexdigest()[:16]
    return plan_id, matched, len(records)


def trash_purge(command, receipts, plan_id=None, approved=False):
    """Remove only recycle-bin copies identical to verified archives; the rest of the bin is untouched."""
    current_id, matched, total = trash_matches(command, receipts)
    preview = {'plan_id': current_id, 'count': len(matched), 'bytes': sum(r['bytes'] for r in matched.values()),
               'receipt_records': total, 'not_in_trash_or_different': total - len({r['path'] for r in matched.values()})}
    if not approved:
        return {**preview, 'applied': False, 'note': 'Only recycle-bin copies identical to verified archives.'}
    if plan_id != current_id:
        raise ValueError('Recycle bin changed since preview; preview again')
    before = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    results, items = [], sorted(matched)
    for offset in range(0, len(items), 100):
        batch = items[offset:offset + 100]
        out, _, _ = shell(command, _delete_script(batch), timeout=600)
        status = _statuses(out)
        results += [{'trash_path': p, 'original': matched[p]['path'], 'local_path': matched[p]['local_path'],
                     'bytes': matched[p]['bytes'],
                     'status': {'GONE': 'deleted', 'FAIL': 'failed'}.get(status.get(p), 'unknown')}
                    for p in batch]
    after = parse_df(media.run(command, 'shell', 'df -k /data').decode())
    out_path = Path(receipts[0]).expanduser().resolve().parent / f'trash-purge-receipt-{current_id}.json'
    result = {'schema': 1, 'plan_id': current_id, 'deleted': sum(r['status'] == 'deleted' for r in results),
              'not_deleted': sum(r['status'] != 'deleted' for r in results),
              'freed': after['available'] - before['available'], 'after_available': after['available'],
              'records': results, 'receipt': str(out_path),
              'note': 'The gallery may list these as missing until it rescans its recycle bin.'}
    media.write_json(out_path, result)
    return result


def main(command, args):
    parser = argparse.ArgumentParser(prog='adbkit storage')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('policy', help='print the effective protection policy (no device access)')
    rep = sub.add_parser('report', help='read-only storage report')
    rep.add_argument('--out', type=Path, required=True)
    rep.add_argument('--large-mb', type=int, default=200)
    clear = sub.add_parser('clear-cache', help='preview or clear app caches')
    clear.add_argument('--approve', action='store_true')
    clear.add_argument('--min-mb', type=int, default=50)
    clear.add_argument('--exclude', action='append', default=[])
    clear.add_argument('--package', action='append', help='only these packages (still subject to the policy)')
    jscan = sub.add_parser('junk-scan', help='read-only junk scan')
    jscan.add_argument('--out', type=Path, required=True)
    japply = sub.add_parser('junk-apply', help='delete approved junk categories of a reviewed scan')
    japply.add_argument('--scan', type=Path, required=True)
    japply.add_argument('--category', action='append', required=True)
    japply.add_argument('--approve', action='store_true')
    purge = sub.add_parser('trash-purge', help='purge recycle-bin copies of archived, deleted media')
    purge.add_argument('--receipt', action='append', required=True)
    purge.add_argument('--plan-id')
    purge.add_argument('--approve', action='store_true')
    remove = sub.add_parser('uninstall', help='preview or uninstall named third-party apps')
    remove.add_argument('--package', action='append', required=True)
    remove.add_argument('--approve', action='store_true')
    plan = sub.add_parser('delete-plan', help='plan deletion of archived media from media-pull receipts')
    plan.add_argument('--receipt', action='append', required=True)
    apply = sub.add_parser('delete-apply', help='delete archived media of an unchanged plan')
    apply.add_argument('--receipt', action='append', required=True)
    apply.add_argument('--plan-id', required=True)
    apply.add_argument('--approve', action='store_true')
    a = parser.parse_args(args)
    if a.action == 'policy':
        print(json.dumps({'policy_file': str(policy_path()), **current_policy().to_json()}, ensure_ascii=False))
        return 0
    if command is None:
        raise ValueError('storage operations need an explicit --serial or --device')
    command = AdbTarget.from_command(command)
    if a.action == 'report':
        result = report(command, large_mb=a.large_mb)
        out = a.out.expanduser().absolute()
        media.write_json(out, result)
        print(json.dumps({'report': str(out), **summarize(result)}, ensure_ascii=False))
    elif a.action == 'clear-cache':
        print(json.dumps(clear_cache(command, a.approve, a.min_mb, tuple(a.exclude), a.package), ensure_ascii=False))
    elif a.action == 'junk-scan':
        result = junk_scan(command)
        out = a.out.expanduser().absolute()
        media.write_json(out, result)
        print(json.dumps({'scan': str(out), **junk_summary(result)}, ensure_ascii=False))
    elif a.action == 'junk-apply':
        reviewed = json.loads(a.scan.read_text(encoding='utf-8'))
        ids = {k: v['plan_id'] for k, v in reviewed['categories'].items()}
        result = junk_apply(command, a.category, ids, a.approve)
        out = a.scan.expanduser().absolute().with_name(a.scan.stem + '-applied.json')
        media.write_json(out, result)
        print(json.dumps({'receipt': str(out), **{k: result[k] for k in ('deleted', 'failed', 'freed', 'after_available')}},
                         ensure_ascii=False))
    elif a.action == 'trash-purge':
        result = trash_purge(command, a.receipt, a.plan_id, a.approve)
        print(json.dumps({k: v for k, v in result.items() if k != 'records'}, ensure_ascii=False))
    elif a.action == 'uninstall':
        print(json.dumps(uninstall(command, a.package, a.approve), ensure_ascii=False))
    elif a.action == 'delete-plan':
        print(json.dumps(delete_plan(command, a.receipt), ensure_ascii=False))
    else:
        result = delete_apply(command, a.receipt, a.plan_id, a.approve)
        print(json.dumps({k: result[k] for k in ('receipt', 'deleted', 'moved_to_gallery_trash', 'freed_bytes')},
                         ensure_ascii=False))
    return 0
