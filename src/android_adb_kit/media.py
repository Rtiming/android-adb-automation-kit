"""Bounded media inventory and verified copy from shared storage; never changes phone files.

Typical flow: :func:`inventory` writes a manifest for an explicit time window,
the user reviews it, :func:`pull` copies the selected ids with SHA-256 checks on
the device before and after the transfer and on the local copy, and writes a
receipt. :func:`preview` additionally renders contact sheets (needs Pillow).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import tempfile
from zoneinfo import ZoneInfo

from .transport import AdbTarget

# Default directories per kind. Paths differ between vendors; pass `directories`
# explicitly for anything else. Vendor examples:
#   Xiaomi/HyperOS recorder: /sdcard/Android/data/com.android.soundrecorder/files, /sdcard/MIUI/sound_recorder
#   WeChat saved images:     /sdcard/Pictures/WeiXin
#   Screenshots:             /sdcard/Pictures/Screenshots or /sdcard/DCIM/Screenshots
ROOTS = {'images': ['/sdcard/DCIM/Camera'],
         'recordings': ['/sdcard/Recordings'],
         'videos': ['/sdcard/DCIM/Camera'],
         'files': []}
# `files` has no extension filter and always needs explicit directories (e.g. Download subfolders).
EXTENSIONS = {'images': {'.jpg', '.jpeg', '.png', '.heic', '.webp', '.dng'},
              'recordings': {'.m4a', '.mp3', '.aac', '.wav', '.flac', '.ogg', '.amr', '.opus'},
              'videos': {'.mp4', '.mov', '.3gp', '.mkv', '.webm'},
              'files': None}
# Vendor private albums are pruned from recursive listings (Xiaomi: MIUI/Gallery/cloud/secretAlbum).
PRIVATE_PRUNE = '*/secretAlbum'
INLINE_LIMIT = 200
FREE_MARGIN = 1 << 30
PULL_BATCH = 64


def adb_exec(argv, timeout=120):
    """Run a full ADB argv (``['adb', '-s', SERIAL, ...]``) through the shared transport."""
    split = 1
    while split < len(argv) and argv[split] in {'-s', '-t', '-H', '-P'}:
        split += 2
    return AdbTarget.from_command(argv[:split]).run(*argv[split:], timeout=timeout)


def run(command, *args, timeout=120):
    r = AdbTarget.from_command(command).run(*args, timeout=timeout)
    if r.returncode:
        raise RuntimeError(r.stderr.decode('utf-8', errors='replace').strip() or f'ADB exit {r.returncode}')
    return r.stdout


def remote_path(value):
    p = PurePosixPath(value)
    if '..' in p.parts or any(c in value for c in '\r\n\0') or not (
            p.is_relative_to('/sdcard') or p.is_relative_to('/storage/emulated/0')):
        raise ValueError('Media path must be inside shared storage, without traversal or line breaks')
    return str(p)


def time_value(value, tz):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return (dt if dt.tzinfo else dt.replace(tzinfo=tz)).timestamp()


def file_time(name, mtime, tz):
    """Capture time from common file-name patterns, else the mtime (flagged as such)."""
    # Recorder names such as "2026年09月29日 15点32分.m4a" (Xiaomi recorder style).
    match = re.search(r'(\d{4})年(\d{2})月(\d{2})日 (\d{2})点(\d{2})分', name)
    if match:
        try:
            return datetime(*map(int, match.groups()), tzinfo=tz).timestamp(), 'filename_local'
        except ValueError:
            pass
    match = re.search(r'Screenshot_(\d{4})-(\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})', name)
    if match:
        try:
            return datetime(*map(int, match.groups()), tzinfo=tz).timestamp(), 'filename_local'
        except ValueError:
            pass
    match = re.search(r'(?:IMG_|VID_|PXL_)(\d{8})_(\d{6})', name)
    if match:
        try:
            return datetime.strptime(''.join(match.groups()), '%Y%m%d%H%M%S').replace(tzinfo=tz).timestamp(), \
                'filename_local'
        except ValueError:
            pass
    return mtime, 'mtime_not_capture_time'


def parse_inventory(data, kind, since, until, tz):
    fields = data.decode('utf-8').split('\0')
    if fields[-1] == '':
        fields.pop()
    if len(fields) % 3:
        raise ValueError('Truncated device inventory')
    rows = []
    for offset in range(0, len(fields), 3):
        size, modified, raw_path = fields[offset:offset + 3]
        path = remote_path(raw_path)
        name = PurePosixPath(path).name
        if EXTENSIONS[kind] is not None and PurePosixPath(path).suffix.lower() not in EXTENSIONS[kind]:
            continue
        mtime = float(modified)
        selected, source = file_time(name, mtime, tz)
        if not since <= selected < until:
            continue
        rows.append({'id': hashlib.sha256(path.encode()).hexdigest()[:12], 'path': path,
                     'filename': name, 'bytes': int(size), 'mtime_epoch': mtime,
                     'time': datetime.fromtimestamp(selected, tz).isoformat(), 'date_source': source,
                     'kind': kind})
    return rows


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write('\n')
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def device_serial(command):
    """Hardware serial; manifests made via ``profile:name`` and via a USB serial are interchangeable."""
    return AdbTarget.from_command(command).identity()


def inventory(command, serial, kind, since, until, directories=None, timezone=None, recursive=False):
    """List shared-storage files of ``kind`` whose capture time lies in ``[since, until)``."""
    if not (directories or ROOTS[kind]):
        raise ValueError(f'kind={kind} needs explicit directories')
    zone = timezone or run(command, 'shell', 'getprop persist.sys.timezone').decode().strip()
    if not zone:
        raise ValueError('Cannot read the phone time zone; pass timezone explicitly')
    tz = ZoneInfo(zone)
    start, end = time_value(since, tz), time_value(until, tz)
    if end <= start:
        raise ValueError('until must be after since (exclusive)')
    rows, coverage = [], []
    for directory in directories or ROOTS[kind]:
        directory = remote_path(directory)
        depth = f"-path {shlex.quote(PRIVATE_PRUNE)} -prune -o" if recursive else '-maxdepth 1'
        cmd = f"find {shlex.quote(directory)} {depth} -type f -printf '%s\\0%T@\\0%p\\0'"
        data = run(command, 'shell', cmd)
        found = parse_inventory(data, kind, start, end, tz)
        if recursive:
            # Keep the sub-folder layout so same-named files from different folders never collide.
            base = PurePosixPath(directory)
            for r in found:
                r['relpath'] = str(base.name / PurePosixPath(r['path']).relative_to(base))
        rows.extend(found)
        coverage.append({'directory': directory, 'status': 'readable', 'matched': len(found)})
    rows = sorted({r['path']: r for r in rows}.values(), key=lambda r: (r['time'], r['path']))
    return {'schema': 1, 'serial': serial, 'hardware_serial': device_serial(command), 'kind': kind, 'timezone': zone,
            'since': datetime.fromtimestamp(start, tz).isoformat(),
            'until_exclusive': datetime.fromtimestamp(end, tz).isoformat(),
            'coverage': coverage, 'recursive': recursive, 'records': rows,
            'note': 'File metadata only; mtime may be import time. Cloud-only assets are not covered.'}


def summarize(result, sample=3):
    """Compact summary; the full records stay in the saved manifest."""
    rows = result['records']

    def count(key):
        return {k: sum(1 for r in rows if key(r) == k) for k in sorted({key(r) for r in rows})}

    def brief(r):
        return {k: r[k] for k in ('id', 'filename', 'time', 'bytes', 'date_source')}

    return {**{k: result[k] for k in ('schema', 'serial', 'kind', 'timezone', 'since', 'until_exclusive', 'coverage')},
            'count': len(rows), 'bytes': sum(r['bytes'] for r in rows),
            'by_directory': count(lambda r: str(PurePosixPath(r['path']).parent)),
            'date_sources': count(lambda r: r['date_source']),
            'first': [brief(r) for r in rows[:sample]],
            'last': [brief(r) for r in rows[-sample:]] if len(rows) > sample else [],
            'note': 'Summary only; read the saved manifest (e.g. with jq) for every record.'}


def hashes(command, paths):
    """SHA-256 of device files, computed on the device in batches of 100."""
    result = {}
    for offset in range(0, len(paths), 100):
        batch = paths[offset:offset + 100]
        raw = run(command, 'shell', 'sha256sum -- ' + ' '.join(shlex.quote(remote_path(p)) for p in batch))
        for line in raw.decode().splitlines():
            match = re.fullmatch(r'([0-9a-f]{64})  (.+)', line)
            if not match:
                raise ValueError('Unparseable device hash output')
            result[match[2]] = match[1]
    if set(result) != set(paths):
        raise ValueError('Incomplete device hashes')
    return result


def local_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def same_device(command, serial, manifest):
    if manifest.get('serial') == serial:
        return True
    return bool(manifest.get('hardware_serial')) and manifest['hardware_serial'] == device_serial(command)


def pull(command, serial, manifest, ids, destination):
    """Copy selected manifest ids (comma-separated, or ``all``) to ``destination``; return the receipt."""
    if manifest.get('schema') != 1 or not same_device(command, serial, manifest):
        raise ValueError('Manifest schema or device serial mismatch')
    records = manifest['records']
    wanted = set(ids.split(','))
    if len({r['id'] for r in records}) != len(records):
        raise ValueError('Duplicate manifest ids')
    if wanted != {'all'} and not wanted <= {r['id'] for r in records}:
        raise ValueError('Unknown selection id')
    selected = [r for r in records if wanted == {'all'} or r['id'] in wanted]
    if not selected:
        raise ValueError('Selection is empty')
    paths = [remote_path(r['path']) for r in selected]
    destination = Path(destination).expanduser().absolute()
    if len(destination.parts) > 2 and destination.parts[1] == 'Volumes':
        # macOS: refuse to write into an unmounted external-volume mount point.
        if not os.path.ismount(Path(*destination.parts[:3])):
            raise ValueError('Destination drive is not mounted')
    destination.mkdir(parents=True, exist_ok=True)
    pending = sum(r['bytes'] for r in selected if not (destination / PurePosixPath(r['path']).name).exists())
    if pending > shutil.disk_usage(destination).free - FREE_MARGIN:
        raise ValueError(f'Destination lacks free space for {pending} bytes plus 1 GiB margin')
    before = hashes(command, paths)
    claimed, plan = {}, []
    for row in selected:
        source = row['path']
        sha = before[source]
        rel = PurePosixPath(row.get('relpath') or PurePosixPath(source).name)
        if '..' in rel.parts or rel.is_absolute():
            raise ValueError('Unsafe relative path in manifest')
        final = destination.joinpath(*rel.parts)

        def taken(f, sha=sha):
            return (f.is_symlink() or f.exists() and (not f.is_file() or local_hash(f) != sha)
                    or claimed.get(f, sha) != sha)

        if taken(final):
            final = final.with_name(f'{final.stem}__{sha[:12]}{final.suffix}')
        if taken(final):
            raise ValueError('Destination collision; no overwrite')
        claimed[final] = sha
        plan.append((row, final, final.exists()))
    reused = [r['path'] for r, _, again in plan if again]
    if reused and hashes(command, reused) != {p: before[p] for p in reused}:
        raise ValueError('Source changed since listing')
    for r, final, again in plan:
        if again and final.stat().st_size != r['bytes']:
            raise ValueError('Manifest size mismatch')
    pending = [(r, f) for r, f, again in plan if not again]
    # One `adb pull` per batch of up to 64 files with unique names; source hashes are re-checked afterwards.
    batches, current, names = [], [], set()
    for r, f in pending:
        name = PurePosixPath(r['path']).name
        if len(current) >= PULL_BATCH or name in names:
            batches.append(current)
            current, names = [], set()
        current.append((r, f))
        names.add(name)
    if current:
        batches.append(current)
    done = set()
    for batch in batches:
        with tempfile.TemporaryDirectory(prefix='.media-pull-', dir=destination) as tmp:
            run(command, 'pull', *[r['path'] for r, _ in batch], tmp, timeout=1800)
            for r, f in batch:
                temp = Path(tmp) / PurePosixPath(r['path']).name
                if f in done:
                    continue  # identical content from another source is already in place
                if temp.stat().st_size != r['bytes'] or local_hash(temp) != before[r['path']]:
                    raise ValueError('Transfer integrity failed')
            batch_paths = [r['path'] for r, _ in batch]
            if hashes(command, batch_paths) != {p: before[p] for p in batch_paths}:
                raise ValueError('Source changed during transfer')
            for r, f in batch:
                if f in done or f.exists():
                    done.add(f)
                    continue
                f.parent.mkdir(parents=True, exist_ok=True)
                temp = Path(tmp) / PurePosixPath(r['path']).name
                try:
                    os.link(temp, f)  # never overwrites: fails if the target exists
                except OSError:
                    with temp.open('rb') as src, f.open('xb') as dst:
                        shutil.copyfileobj(src, dst)
                    if local_hash(f) != before[r['path']]:
                        raise ValueError('Local readback failed')
                done.add(f)
    transferred = [{**r, 'local_path': str(f), 'sha256': before[r['path']], 'byte_integrity': 'passed',
                    'transfer': 'reused_verified' if again else 'copied'} for r, f, again in plan]
    identity = hashlib.sha256(json.dumps([(r['path'], r['sha256']) for r in transferred]).encode()).hexdigest()[:16]
    receipt = destination / f'media-receipt-{identity}.json'
    result = {'schema': 1, 'serial': serial, 'hardware_serial': manifest.get('hardware_serial'),
              'timezone': manifest['timezone'], 'receipt': str(receipt), 'records': transferred}
    write_json(receipt, result)
    return result


def make_sheet(paths, out, columns, cell=360):
    """Render a numbered contact sheet of ``paths``; reuse an existing sheet built from the same sources."""
    out = Path(out)
    receipt = Path(str(out) + '.receipt.json')
    sources = [str(Path(p).resolve()) for p in paths]
    if out.exists() and receipt.exists():
        old = json.loads(receipt.read_text(encoding='utf-8'))
        if [s['path'] for s in old.get('sources', [])] == sources:
            return 'reused'
        raise ValueError(f'Existing contact sheet has different sources: {out}')
    try:
        from PIL import Image, ImageDraw, ImageOps
    except ImportError:
        raise RuntimeError('Contact sheets need Pillow: pip install "android-adb-automation-kit[image]"') from None
    try:  # optional HEIC support
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    label = 28
    rows = max(1, math.ceil(len(paths) / columns))
    sheet = Image.new('RGB', (columns * cell, rows * (cell + label)), 'white')
    draw = ImageDraw.Draw(sheet)
    for index, path in enumerate(paths):
        x, y = (index % columns) * cell, (index // columns) * (cell + label)
        try:
            with Image.open(path) as image:
                image = ImageOps.exif_transpose(image)
                image.thumbnail((cell - 8, cell - 8))
                image = image.convert('RGB')
                sheet.paste(image, (x + (cell - image.width) // 2, y + label + (cell - image.height) // 2))
        except (OSError, ValueError, Image.DecompressionBombError):
            draw.rectangle([x + 4, y + label + 4, x + cell - 4, y + label + cell - 4], outline='gray')
            draw.text((x + 12, y + label + 12), 'unreadable', fill='gray')
        draw.text((x + 6, y + 6), str(index + 1), fill='black')
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.sheet-', suffix='.jpg', dir=out.parent)
    os.close(fd)
    try:
        sheet.save(temp, format='JPEG', quality=85)
        os.replace(temp, out)
    finally:
        Path(temp).unlink(missing_ok=True)
    write_json(receipt, {'schema': 1, 'columns': columns,
                         'sources': [{'path': s, 'bytes': Path(s).stat().st_size} for s in sources]})
    return 'created'


def preview(command, serial, manifest, ids, destination, columns=6, per_sheet=36, workers=4):
    """Pull the selected originals (verified like :func:`pull`) and build contact sheets.

    Returns an index mapping each sheet cell number to its manifest id.
    """
    if not 1 <= columns <= 8:
        raise ValueError('columns must be between 1 and 8')
    if not 1 <= per_sheet <= 64:
        raise ValueError('per_sheet must be between 1 and 64')
    destination = Path(destination).expanduser().absolute()
    pulled = pull(command, serial, manifest, ids, destination / 'originals')
    rows = sorted(pulled['records'], key=lambda r: (r['time'], r['path']))
    sheets_dir = destination / 'sheets'
    sheets_dir.mkdir(parents=True, exist_ok=True)
    batches = []
    for n, offset in enumerate(range(0, len(rows), per_sheet), 1):
        batch = rows[offset:offset + per_sheet]
        key = hashlib.sha256(json.dumps([r['sha256'] for r in batch]).encode()).hexdigest()[:10]
        batches.append((sheets_dir / f'sheet-{n:02d}-{key}.jpg', batch))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(batches)))) as pool:
        states = list(pool.map(lambda b: make_sheet([Path(r['local_path']) for r in b[1]], b[0], columns), batches))
    index = [{'sheet': str(out), 'status': state,
              'cells': [{'cell': i, 'id': r['id'], 'filename': r['filename'], 'time': r['time'],
                         'local_path': r['local_path']} for i, r in enumerate(batch, 1)]}
             for (out, batch), state in zip(batches, states)]
    result = {'schema': 1, 'serial': serial, 'pull_receipt': pulled['receipt'], 'count': len(rows),
              'columns': columns, 'per_sheet': per_sheet, 'sheets': index}
    identity = hashlib.sha256(json.dumps([r['sha256'] for r in rows]).encode()).hexdigest()[:16]
    result['index'] = str(destination / f'preview-index-{identity}.json')
    write_json(Path(result['index']), result)
    return result


def main(command, serial, args):
    command = AdbTarget.from_command(command)
    parser = argparse.ArgumentParser(prog='adbkit')
    sub = parser.add_subparsers(dest='action', required=True)
    listing = sub.add_parser('media-list', help='save a manifest of media in a time window')
    listing.add_argument('--kind', choices=list(ROOTS), required=True)
    listing.add_argument('--since', required=True)
    listing.add_argument('--until', required=True, help='exclusive end')
    listing.add_argument('--directory', action='append', help='shared-storage directory (repeatable)')
    listing.add_argument('--tz', help='IANA time zone; defaults to the phone time zone')
    listing.add_argument('--recursive', action='store_true', help='include sub-folders and keep their layout on pull')
    listing.add_argument('--out', type=Path, required=True)
    copying = sub.add_parser('media-pull', help='copy selected manifest ids with hash verification')
    copying.add_argument('--manifest', type=Path, required=True)
    copying.add_argument('--ids', required=True, help='comma-separated ids from a reviewed manifest, or explicit all')
    copying.add_argument('--destination', type=Path, required=True)
    viewing = sub.add_parser('media-preview', help='pull selected images and build numbered contact sheets')
    viewing.add_argument('--manifest', type=Path, required=True)
    viewing.add_argument('--ids', required=True, help='comma-separated ids, or explicit all')
    viewing.add_argument('--destination', type=Path, required=True)
    viewing.add_argument('--columns', type=int, default=6)
    viewing.add_argument('--per-sheet', type=int, default=36)
    a = parser.parse_args(args)
    if a.action == 'media-list':
        result = inventory(command, serial, a.kind, a.since, a.until, a.directory, a.tz, a.recursive)
        write_json(a.out.expanduser().absolute(), result)
        print(json.dumps({'manifest': str(a.out.expanduser().absolute()), **summarize(result)}, ensure_ascii=False))
    elif a.action == 'media-preview':
        result = preview(command, serial, json.loads(a.manifest.read_text(encoding='utf-8')), a.ids, a.destination,
                         a.columns, a.per_sheet)
        print(json.dumps({'index': result['index'], 'count': result['count'],
                          'sheets': [s['sheet'] for s in result['sheets']]}, ensure_ascii=False))
    else:
        result = pull(command, serial, json.loads(a.manifest.read_text(encoding='utf-8')), a.ids, a.destination)
        print(json.dumps({'receipt': result['receipt'], 'count': len(result['records']),
                          'bytes': sum(r['bytes'] for r in result['records'])}, ensure_ascii=False))
    return 0
