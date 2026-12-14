import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from android_adb_kit import media

HW = 'phone1234'


class MediaTests(unittest.TestCase):
    def test_window_filename_time_and_import_time(self):
        tz = ZoneInfo('Asia/Shanghai')
        start = media.time_value('2026-09-29', tz)
        end = media.time_value('2026-09-30', tz)
        data = (f'7\0{start}\0/sdcard/DCIM/Camera/IMG_20260928_120000.jpg\0'
                f'8\0{end}\0/sdcard/DCIM/Camera/IMG_20260929_153000.jpg\0'
                f'9\0{start}\0/sdcard/Pictures/Saved/分享 空格.jpg\0').encode()
        rows = media.parse_inventory(data, 'images', start, end, tz)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['date_source'], 'filename_local')
        self.assertEqual(rows[1]['date_source'], 'mtime_not_capture_time')
        self.assertIn('+08:00', rows[0]['time'])

    def test_recording_name_and_boundary(self):
        tz = ZoneInfo('Asia/Shanghai')
        ts, source = media.file_time('2026年09月29日 15点32分.m4a', 0, tz)
        self.assertEqual(ts, media.time_value('2026-09-29T15:32:00+08:00', tz))
        self.assertEqual(source, 'filename_local')
        shot, source = media.file_time('Screenshot_2026-10-01-09-34-50-807_com.example.app.jpg', 0, tz)
        self.assertEqual((shot, source), (media.time_value('2026-10-01T09:34:50+08:00', tz), 'filename_local'))
        pixel, _ = media.file_time('PXL_20261001_093450123.jpg', 0, tz)
        self.assertEqual(pixel, media.time_value('2026-10-01T09:34:50+08:00', tz))
        data = f'4\0{ts}\0/sdcard/other.m4a\0'.encode()
        self.assertEqual(media.parse_inventory(data, 'recordings', ts - 1, ts, tz), [])
        with self.assertRaises(ValueError):
            media.parse_inventory(b'partial', 'images', 0, 1, tz)

    def test_paths_and_denied_inventory_fail_explicitly(self):
        for path in ('/data/data/private', '/sdcard/../data/file', '/sdcard/a\nb'):
            with self.assertRaises(ValueError):
                media.remote_path(path)
        with patch.object(media, 'run', side_effect=RuntimeError('Permission denied')):
            with self.assertRaisesRegex(RuntimeError, 'Permission denied'):
                media.inventory(['adb'], 'selected', 'images', '2026-09-29', '2026-09-30', timezone='Asia/Shanghai')

    def test_inventory_records_hardware_identity_and_quotes_directories(self):
        tz = ZoneInfo('UTC')
        start = media.time_value('2026-09-29', tz)
        listing = f'5\0{start}\0/sdcard/DCIM/Camera/IMG_20260929_000000.jpg\0'.encode()
        commands = []

        def fake_run(command, *args, **kwargs):
            commands.append(args)
            return b'UTC\n' if 'getprop' in args[-1] else listing

        with patch.object(media, 'run', side_effect=fake_run), patch.object(media, 'device_serial', return_value=HW):
            result = media.inventory(['adb'], 'profile:phone', 'images', '2026-09-29', '2026-09-30',
                                     directories=["/sdcard/DCIM/Camera"], recursive=True)
        self.assertEqual((result['hardware_serial'], result['timezone'], len(result['records'])), (HW, 'UTC', 1))
        self.assertEqual(result['records'][0]['relpath'], 'Camera/IMG_20260929_000000.jpg')
        self.assertIn("-path '*/secretAlbum' -prune", commands[-1][-1])
        with patch.object(media, 'run', return_value=b'\n'):
            with self.assertRaisesRegex(ValueError, 'time zone'):
                media.inventory(['adb'], 's', 'images', '2026-09-29', '2026-09-30')

    def test_copy_is_verified_and_preserves_collision(self):
        payload = b'original'
        sha = hashlib.sha256(payload).hexdigest()
        source = '/sdcard/recordings/录音 (1).m4a'
        manifest = {'schema': 1, 'serial': 'device', 'timezone': 'Asia/Shanghai',
                    'records': [{'id': 'abc', 'path': source, 'bytes': len(payload)}]}

        def fake_run(command, *args, **kwargs):
            self.assertEqual(args[0], 'pull')
            (Path(args[-1]) / Path(args[1]).name).write_bytes(payload)
            return b''

        with tempfile.TemporaryDirectory() as d, patch.object(media, 'run', side_effect=fake_run) as run, \
                patch.object(media, 'hashes', return_value={source: sha}):
            old = Path(d) / '录音 (1).m4a'
            old.write_bytes(b'keep')
            result = media.pull(['adb'], 'device', manifest, 'abc', d)
            self.assertEqual(old.read_bytes(), b'keep')
            self.assertEqual(Path(result['records'][0]['local_path']).read_bytes(), payload)
            self.assertEqual(json.loads(Path(result['receipt']).read_text())['records'][0]['sha256'], sha)
            again = media.pull(['adb'], 'device', manifest, 'abc', d)
            self.assertEqual(result['receipt'], again['receipt'])
            self.assertEqual(run.call_count, 1)
            self.assertEqual(again['records'][0]['transfer'], 'reused_verified')

    def test_wrong_serial_or_changed_source_never_publishes(self):
        source = '/sdcard/a.m4a'
        manifest = {'schema': 1, 'serial': 'device', 'timezone': 'UTC', 'records': [{'id': 'a', 'path': source, 'bytes': 3}]}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(media, 'device_serial', return_value='other-hw'):
                with self.assertRaises(ValueError):
                    media.pull(['adb'], 'other', manifest, 'a', d)
            with self.assertRaises(ValueError):
                media.pull(['adb'], 'device', manifest, 'missing', d)

            def fake_run(command, *args, **kwargs):
                (Path(args[-1]) / Path(args[1]).name).write_bytes(b'bad')
                return b''

            with patch.object(media, 'hashes', return_value={source: '0' * 64}), \
                    patch.object(media, 'run', side_effect=fake_run):
                with self.assertRaises(ValueError):
                    media.pull(['adb'], 'device', manifest, 'a', d)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_hash_paths_are_shell_quoted(self):
        source = "/sdcard/录音 ' $x.m4a"
        sha = 'a' * 64
        with patch.object(media, 'run', return_value=f'{sha}  {source}\n'.encode()) as run:
            self.assertEqual(media.hashes(['adb'], [source]), {source: sha})
            self.assertEqual(run.call_args.args[-1], 'sha256sum -- ' + shlex.quote(source))
        with patch.object(media, 'run', return_value=b''):
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                media.hashes(['adb'], [source])

    def test_local_hash_streams_large_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'big.bin'
            data = os.urandom((1 << 20) + 17)
            path.write_bytes(data)
            self.assertEqual(media.local_hash(path), hashlib.sha256(data).hexdigest())

    def test_summary_keeps_full_records_out_of_reply(self):
        rows = [{'id': str(i), 'path': f'/sdcard/DCIM/Camera/IMG_{i}.jpg', 'filename': f'IMG_{i}.jpg', 'time': str(i),
                 'bytes': 10, 'date_source': 'filename_local' if i % 2 else 'mtime_not_capture_time'}
                for i in range(500)]
        result = {'schema': 1, 'serial': 'profile:phone', 'kind': 'images', 'timezone': 'UTC', 'since': 'a',
                  'until_exclusive': 'b', 'coverage': [], 'records': rows}
        summary = media.summarize(result)
        self.assertEqual((summary['count'], summary['bytes']), (500, 5000))
        self.assertEqual(summary['by_directory'], {'/sdcard/DCIM/Camera': 500})
        self.assertEqual(summary['date_sources'], {'filename_local': 250, 'mtime_not_capture_time': 250})
        self.assertEqual(len(summary['first']) + len(summary['last']), 6)
        self.assertLess(len(json.dumps(summary)), 3000)

    def test_files_kind_needs_directories_and_skips_extension_filter(self):
        with self.assertRaisesRegex(ValueError, 'directories'):
            media.inventory(['adb'], 's', 'files', '2026-09-29', '2026-09-30', timezone='UTC')
        tz = ZoneInfo('UTC')
        start = media.time_value('2026-09-29', tz)
        rows = media.parse_inventory(f'5\0{start}\0/sdcard/Download/a.zip\0'.encode(), 'files', start, start + 1, tz)
        self.assertEqual(rows[0]['filename'], 'a.zip')
        video = media.parse_inventory(f'5\0{start}\0/sdcard/DCIM/Camera/VID_20260929_000000.mp4\0'.encode(),
                                      'videos', start, start + 1, tz)
        self.assertEqual(video[0]['date_source'], 'filename_local')

    def test_profile_and_usb_serial_share_manifest_by_hardware(self):
        manifest = {'schema': 1, 'serial': 'profile:phone', 'hardware_serial': HW, 'records': []}
        with patch.object(media, 'device_serial', return_value=HW):
            self.assertTrue(media.same_device(['adb', '-s', HW], HW, manifest))
        with patch.object(media, 'device_serial', return_value='other'):
            self.assertFalse(media.same_device(['adb'], HW, manifest))
        self.assertFalse(media.same_device(['adb'], 'x', {'serial': 'profile:phone'}))

    def test_pull_refuses_when_destination_lacks_space(self):
        manifest = {'schema': 1, 'serial': 'd', 'timezone': 'UTC', 'records': [{'id': 'a', 'path': '/sdcard/a.jpg', 'bytes': 10}]}
        usage = shutil._ntuple_diskusage(1, 1, 100)
        with tempfile.TemporaryDirectory() as d, patch.object(media.shutil, 'disk_usage', return_value=usage), \
                patch.object(media, 'hashes') as h:
            with self.assertRaisesRegex(ValueError, 'free space'):
                media.pull(['adb'], 'd', manifest, 'a', d)
            h.assert_not_called()

    def test_preview_maps_sheet_cells_to_manifest_ids(self):
        rows = [{'id': f'id{i}', 'path': f'/sdcard/DCIM/Camera/IMG_{i}.jpg', 'filename': f'IMG_{i}.jpg',
                 'time': f'2026-01-0{i}', 'bytes': 1, 'local_path': '', 'sha256': str(i) * 64} for i in range(1, 6)]
        calls = []

        def fake_sheet(paths, out, columns):
            calls.append((len(paths), columns))
            Path(out).write_bytes(b'jpg')
            return 'created'

        with tempfile.TemporaryDirectory() as d:
            for r in rows:
                r['local_path'] = str(Path(d) / r['filename'])
            pulled = {'receipt': str(Path(d) / 'r.json'), 'records': list(reversed(rows))}
            with patch.object(media, 'pull', return_value=pulled), patch.object(media, 'make_sheet', side_effect=fake_sheet):
                result = media.preview(['adb'], 'd', {}, 'all', d, columns=2, per_sheet=2)
            self.assertEqual(sorted(calls), [(1, 2), (2, 2), (2, 2)])
            self.assertEqual([c['id'] for s in result['sheets'] for c in s['cells']], [r['id'] for r in rows])
            self.assertEqual(result['sheets'][0]['cells'][1]['cell'], 2)
            self.assertTrue(Path(result['index']).is_file())
            with self.assertRaises(ValueError):
                media.preview(['adb'], 'd', {}, 'all', d, columns=9)

    def test_contact_sheet_is_rendered_and_reused(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow is needed for contact sheets')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = []
            for i, color in enumerate(('red', 'green', 'blue')):
                path = root / f'IMG_{i}.jpg'
                Image.new('RGB', (64, 32), color).save(path)
                paths.append(path)
            broken = root / 'broken.jpg'
            broken.write_bytes(b'not an image')
            out = root / 'sheets' / 'sheet.jpg'
            self.assertEqual(media.make_sheet([*paths, broken], out, 2, cell=80), 'created')
            with Image.open(out) as sheet:
                self.assertEqual(sheet.size, (160, 2 * (80 + 28)))
            self.assertEqual(media.make_sheet([*paths, broken], out, 2, cell=80), 'reused')
            with self.assertRaisesRegex(ValueError, 'different sources'):
                media.make_sheet(paths, out, 2)

    def test_batch_pull_keeps_tree_and_splits_same_names(self):
        files = {'/sdcard/Download/A/x.pdf': b'one', '/sdcard/Download/B/x.pdf': b'two', '/sdcard/Download/A/y.pdf': b'three'}
        sha = {p: hashlib.sha256(b).hexdigest() for p, b in files.items()}
        records = [{'id': str(i), 'path': p, 'bytes': len(b), 'relpath': 'Download/' + p.split('/Download/')[1]}
                   for i, (p, b) in enumerate(files.items())]
        manifest = {'schema': 1, 'serial': 'd', 'timezone': 'UTC', 'records': records}
        pulls = []

        def fake_run(command, *args, **kwargs):
            pulls.append(args[1:-1])
            for src in args[1:-1]:
                (Path(args[-1]) / Path(src).name).write_bytes(files[src])
            return b''

        def fake_hashes(command, paths):
            return {p: sha[p] for p in paths}

        with tempfile.TemporaryDirectory() as d, patch.object(media, 'run', side_effect=fake_run), \
                patch.object(media, 'hashes', side_effect=fake_hashes):
            result = media.pull(['adb'], 'd', manifest, 'all', d)
            self.assertEqual(len(pulls), 2)  # the two x.pdf files go into separate batches
            self.assertEqual((Path(d) / 'Download/B/x.pdf').read_bytes(), b'two')
            self.assertEqual((Path(d) / 'Download/A/y.pdf').read_bytes(), b'three')
            self.assertEqual(len(result['records']), 3)
            again = media.pull(['adb'], 'd', manifest, 'all', d)
            self.assertEqual(len(pulls), 2)
            self.assertTrue(all(r['transfer'] == 'reused_verified' for r in again['records']))
            bad = dict(manifest, records=[dict(records[0], relpath='../escape.pdf')])
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                media.pull(['adb'], 'd', bad, 'all', d)


if __name__ == '__main__':
    unittest.main()
