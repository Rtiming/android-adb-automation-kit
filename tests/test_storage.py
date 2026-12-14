import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from android_adb_kit import media
from android_adb_kit import storage

DISKSTATS = '''Data-Free: 2949040K / 501977068K total = 0% free
App Size: 100
App Data Size: 300
App Cache Size: 40
Photos Size: 7
Videos Size: 8
Package Names: ["com.tencent.mm","com.other"]
App Sizes: [10,20]
App Data Sizes: [200,100]
Cache Sizes: [30,10]
'''
DF = b'F 1K Used Available\n/x 100 50 40 50% /data\n'


class StorageTests(unittest.TestCase):
    def test_parsers(self):
        df = storage.parse_df('Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/x 100 90 10 90% /data\n')
        self.assertEqual(df, {'total': 102400, 'used': 92160, 'available': 10240})
        cats, apps = storage.parse_diskstats(DISKSTATS)
        self.assertEqual(cats['app_cache'], 40)
        self.assertEqual(apps[0], {'package': 'com.tencent.mm', 'apk': 10, 'data': 200, 'cache': 30})
        with self.assertRaises(ValueError):
            storage.parse_diskstats('Package Names: ["a"]\nApp Sizes: [1,2]\nApp Data Sizes: [1]\nCache Sizes: [1]\n')
        rows = storage.parse_du('4\t/sdcard/DCIM\n9\t/sdcard/Android/data/x\nbad line\n')
        self.assertEqual([r['path'] for r in rows], ['/sdcard/Android/data/x', '/sdcard/DCIM'])
        self.assertEqual(storage.hint('/sdcard/Android/data/x')['channel'], 'in-app')
        self.assertEqual(storage.hint('/sdcard/DCIM/Camera/a.jpg')['channel'], 'archive-delete')
        self.assertEqual(storage.hint('/sdcard/DCIM/.globalTrash/.VID_1.mp4')['channel'], 'in-app')

    def test_clear_cache_protects_chat_and_payment(self):
        stats = DISKSTATS.replace('["com.tencent.mm","com.other"]',
                                  '["com.tencent.mm","com.other","com.tencent.mobileqq","com.eg.android.AlipayGphone",'
                                  '"com.yitong.mbank.psbc","com.small"]')
        stats = stats.replace('App Sizes: [10,20]', 'App Sizes: [1,1,1,1,1,1]').replace(
            'App Data Sizes: [200,100]', 'App Data Sizes: [1,1,1,1,1,1]')
        mb = 1 << 20
        stats = stats.replace('Cache Sizes: [30,10]', f'Cache Sizes: [{900*mb},{300*mb},{90*mb},{80*mb},{70*mb},{mb}]')
        calls = []

        def fake_run(command, *args, **kw):
            return (stats if 'diskstats' in args[-1] else DF.decode()).encode()

        def fake_shell(command, script, timeout=300):
            calls.append(script)
            return ('Success', '', 0)

        with patch.object(media, 'run', side_effect=fake_run), patch.object(storage, 'shell', side_effect=fake_shell):
            preview = storage.clear_cache(['adb'])
            self.assertEqual([p['package'] for p in preview['packages']], ['com.other'])
            self.assertFalse(preview['applied'])
            self.assertEqual(calls, [])
            self.assertIn('com.tencent.mm', preview['protected'])
            done = storage.clear_cache(['adb'], approved=True)
            self.assertEqual(calls, ['pm clear --cache-only com.other'])
            with self.assertRaisesRegex(ValueError, 'Protected'):
                storage.clear_cache(['adb'], approved=True, packages=['com.tencent.mobileqq'])
            self.assertEqual(storage.clear_cache(['adb'], exclude=('com.other',))['count'], 0)
        self.assertEqual(done['results'][0]['status'], 'ok')
        stats2 = stats.replace('"com.small"]', '"com.small2"]').replace(f',{mb}]', f',{200*mb}]')

        def hang(command, script, timeout=300):
            raise subprocess.TimeoutExpired(script, timeout)

        def fake_run2(command, *args, **kw):
            return (stats2 if 'diskstats' in args[-1] else DF.decode()).encode()

        with patch.object(media, 'run', side_effect=fake_run2), patch.object(storage, 'shell', side_effect=hang):
            stuck = storage.clear_cache(['adb'], approved=True)
        self.assertEqual([r['status'] for r in stuck['results']], ['timeout_unknown', 'not_attempted'])
        self.assertIn('Settings', stuck['note'])
        for pkg in ('com.tencent.mm', 'com.tencent.mobileqq', 'com.eg.android.AlipayGphone', 'com.android.bankabc',
                    'com.unionpay', 'com.chinamworld.main', 'cmb.pb', 'com.jd.jrapp', 'com.mipay.wallet',
                    'com.tdx.AndroidNew', 'cn.gov.tax.its', 'com.tencent.androidqqmail', 'com.tencent.wework',
                    'com.whatsapp', 'org.telegram.messenger', 'com.paypal.android.p2pmobile'):
            self.assertTrue(storage.protected(pkg), pkg)
        self.assertFalse(storage.protected('com.tencent.tmgp.supercell.clashofclans'))
        self.assertFalse(storage.protected('com.tencent.docs'))

    def test_large_files_use_allocated_size(self):
        text = '9842652902 128 512 1784000000 /sdcard/Download/archive 6.3.zipx\n' \
               '600000000 1171876 512 1784000000 /sdcard/DCIM/Camera/VID_1.mp4\nsecond line of name\n'
        rows = storage.parse_large(text)
        self.assertEqual(rows[0]['path'], '/sdcard/DCIM/Camera/VID_1.mp4\nsecond line of name')
        self.assertTrue(rows[1]['sparse'])
        self.assertFalse(rows[0]['sparse'])
        self.assertEqual(rows[1]['allocated'], 65536)
        with self.assertRaises(ValueError):
            storage.parse_large('garbage\n')

    def test_standby_last_used_and_unused_apps(self):
        text = ('x\nUser 0 App Standby States:\n'
                '  package=com.game u=0 bucket=40 reason=f used=+106d22h46m39s897ms usedByUser=+106d22h47m16s336ms usedScr=+1d\n'
                '  package=com.tencent.mm u=0 bucket=5 reason=d used=+8m12s254ms usedByUser=+8m12s254ms usedScr=+1d\n'
                '  package=com.never u=0 bucket=10 reason=d used=<uninitialized> usedByUser=<uninitialized> usedScr=x\n'
                '\nUser 999 App Standby States:\n  package=com.game u=999 bucket=5 reason=d used=+1m usedByUser=+1m usedScr=x\n')
        used = storage.parse_standby(text)
        self.assertEqual(used['com.game'], 106.9)
        self.assertEqual(used['com.tencent.mm'], 0.0)
        self.assertIsNone(used['com.never'])
        G = 1 << 30
        apps = [{'package': 'com.game', 'apk': G, 'data': G, 'cache': 0, 'last_used_days': 106.9, 'third_party': True},
                {'package': 'com.tencent.mm', 'apk': G, 'data': 9 * G, 'cache': 0, 'last_used_days': 90, 'third_party': True},
                {'package': 'com.termux', 'apk': G, 'data': G, 'cache': 0, 'last_used_days': 90, 'third_party': True},
                {'package': 'com.vendor.sys', 'apk': G, 'data': G, 'cache': 0, 'last_used_days': 90, 'third_party': False},
                {'package': 'com.recent', 'apk': G, 'data': G, 'cache': 0, 'last_used_days': 2, 'third_party': True}]
        self.assertEqual([a['package'] for a in storage.unused_apps(apps)], ['com.game'])

    def test_uninstall_guards_preview_and_stop(self):
        stats = DISKSTATS.replace('com.other', 'com.game')
        standby = 'User 0 App Standby States:\n  package=com.game u=0 bucket=40 reason=f used=+100d usedByUser=+100d usedScr=x\n'

        def fake_run(command, *args, **kw):
            cmd = args[-1]
            if 'list packages' in cmd:
                return b'package:com.game\npackage:com.termux\npackage:com.tencent.mm\npackage:com.game2\n'
            if 'diskstats' in cmd:
                return stats.encode()
            if 'usagestats' in cmd:
                return standby.encode()
            return DF

        calls = []

        def fake_shell(command, script, timeout=300):
            calls.append(script)
            return ('Success', '', 0)

        with patch.object(media, 'run', side_effect=fake_run), patch.object(storage, 'shell', side_effect=fake_shell):
            for bad, msg in ((['com.tencent.mm'], 'Protected'), (['com.termux'], 'Protected'),
                             (['com.vendor.sys'], 'Not installed')):
                with self.assertRaisesRegex(ValueError, msg):
                    storage.uninstall(['adb'], bad, approved=True)
            with self.assertRaises(ValueError):
                storage.uninstall(['adb'], [])
            preview = storage.uninstall(['adb'], ['com.game'])
            self.assertFalse(preview['applied'])
            self.assertEqual(calls, [])
            self.assertEqual(preview['packages'][0]['last_used_days'], 100.0)
            done = storage.uninstall(['adb'], ['com.game'], approved=True)
            self.assertEqual(calls, ['pm uninstall com.game'])
            self.assertEqual(done['results'][0]['status'], 'uninstalled')

        def hang(command, script, timeout=300):
            raise subprocess.TimeoutExpired(script, timeout)

        with patch.object(media, 'run', side_effect=fake_run), patch.object(storage, 'shell', side_effect=hang):
            stuck = storage.uninstall(['adb'], ['com.game', 'com.game2'], approved=True)
        self.assertEqual([r['status'] for r in stuck['results']], ['timeout_unknown', 'not_attempted'])

    def _receipt(self, d, path='/sdcard/DCIM/Camera/a.jpg', payload=b'photo', hardware='hw'):
        local = Path(d) / 'archive' / 'a.jpg'
        local.parent.mkdir(exist_ok=True)
        local.write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest()
        receipt = Path(d) / 'archive' / 'media-receipt.json'
        receipt.write_text(json.dumps({'schema': 1, 'serial': 'profile:phone', 'hardware_serial': hardware,
                                       'records': [{'path': path, 'bytes': len(payload), 'sha256': sha,
                                                    'local_path': str(local)}]}))
        return str(receipt), sha

    def test_delete_guards(self):
        with tempfile.TemporaryDirectory() as d, patch.object(storage, 'temp_roots', return_value=set()), \
                patch.object(media, 'device_serial', return_value='hw'):
            receipt, sha = self._receipt(d)
            with patch.object(media, 'hashes', return_value={'/sdcard/DCIM/Camera/a.jpg': sha}):
                plan = storage.delete_plan(['adb'], [receipt])
                self.assertEqual((plan['count'], plan['bytes']), (1, 5))
                with self.assertRaisesRegex(ValueError, 'approval'):
                    storage.delete_apply(['adb'], [receipt], plan['plan_id'])
                with self.assertRaisesRegex(ValueError, 'Plan changed'):
                    storage.delete_apply(['adb'], [receipt], 'x', True)
            with patch.object(media, 'hashes', return_value={'/sdcard/DCIM/Camera/a.jpg': '0' * 64}):
                with self.assertRaisesRegex(ValueError, 'changed'):
                    storage.delete_plan(['adb'], [receipt])
            Path(json.loads(Path(receipt).read_text())['records'][0]['local_path']).write_bytes(b'other')
            with self.assertRaisesRegex(ValueError, 'Local archive'):
                storage.delete_plan(['adb'], [receipt])
        with tempfile.TemporaryDirectory() as d, patch.object(storage, 'temp_roots', return_value=set()), \
                patch.object(media, 'device_serial', return_value='hw'):
            receipt, _ = self._receipt(d, path='/sdcard/Android/data/com.example/f.jpg')
            with self.assertRaisesRegex(ValueError, 'inside its app'):
                storage.delete_plan(['adb'], [receipt])
            for path in ('/sdcard/Download/QQ/f.pdf', '/sdcard/Android/media/com.whatsapp/WhatsApp/Media/a.jpg',
                         '/sdcard/Telegram/x.mp4'):
                receipt, _ = self._receipt(d, path=path)
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'never deleted'):
                    storage.delete_plan(['adb'], [receipt])
            receipt, _ = self._receipt(d, hardware='other')
            with self.assertRaisesRegex(ValueError, 'another phone'):
                storage.delete_plan(['adb'], [receipt])
        with tempfile.TemporaryDirectory() as d, patch.object(storage, 'temp_roots', return_value={Path(d).resolve()}), \
                patch.object(media, 'device_serial', return_value='hw'):
            receipt, _ = self._receipt(d)
            with self.assertRaisesRegex(ValueError, 'temporary'):
                storage.delete_plan(['adb'], [receipt])

    def test_delete_apply_removes_only_verified_files(self):
        with tempfile.TemporaryDirectory() as d, patch.object(storage, 'temp_roots', return_value=set()), \
                patch.object(media, 'device_serial', return_value='hw'):
            receipt, sha = self._receipt(d)
            calls = []
            listings = iter([('.\n..\n..old.jpg\n', '', 0), ('.\n..\n..old.jpg\n.a.jpg\n', '', 0)])

            def fake_shell(command, script, timeout=300):
                if script.startswith('ls -a'):
                    return next(listings)
                calls.append(script)
                return ('GONE /sdcard/DCIM/Camera/a.jpg\n' + storage.SCAN_END, '', 0)

            with patch.object(media, 'hashes', return_value={'/sdcard/DCIM/Camera/a.jpg': sha}), \
                    patch.object(storage, 'shell', side_effect=fake_shell):
                plan = storage.delete_plan(['adb'], [receipt])
                result = storage.delete_apply(['adb'], [receipt], plan['plan_id'], True)
            self.assertEqual((result['moved_to_gallery_trash'], result['deleted'], result['freed_bytes'],
                              result['not_deleted']), (1, 0, 0, 0))
            self.assertEqual(len(calls), 1)
            self.assertIn('p=/sdcard/DCIM/Camera/a.jpg; rm -- "$p"', calls[0])
            self.assertTrue(Path(result['receipt']).is_file())
            self.assertTrue(Path(json.loads(Path(receipt).read_text())['records'][0]['local_path']).is_file())

    def test_junk_classification_and_guards(self):
        day = 86400
        now = 1_800_000_000
        files = ''.join(f'{n} {n // 512} 512 {t} {p}\n' for n, t, p in [
            (1 << 30, now - 30 * day, '/sdcard/Android/data/com.game/files/old_apkupdate.apk'),
            (1 << 30, now - day // 2, '/sdcard/Android/data/com.game/files/new_apkupdate.apk'),
            (5 << 20, now - 30 * day, '/sdcard/Download/tool.dmg'),
            (4 << 20, now - 30 * day, '/sdcard/Android/data/com.app/files/a.log'),
            (4 << 20, now - 60, '/sdcard/Android/data/com.app/files/live.log'),
            (4 << 20, now - 30 * day, '/sdcard/Android/data/com.chinamworld.main/files/a.log'),
            (4 << 20, now - 30 * day, '/sdcard/Download/QQ/x.log'),
            (9 << 20, now - 30 * day, '/sdcard/Download/BrowserDownloads/v.vdat')])
        dirs = ('#DIRS\n600000 1 /sdcard/Pictures/.thumbnails\n10 1 /sdcard/Android/data/com.app/cache\n'
                '99 1 /sdcard/Android/data/com.app/files/x/cache\n5 1 /sdcard/Android/data/com.tencent.androidqqmail/cache\n'
                '7 1 /sdcard/Download/BrowserDownloads/a.m3u8_contents\n')
        items = storage.classify_junk(files + dirs, {'com.game', 'com.app'}, {'com.game': now - day}, now)
        got = {(i['category'], i['path'].rsplit('/', 1)[-1]) for i in items}
        self.assertEqual(got, {('stale_installers', 'old_apkupdate.apk'), ('installer_files', 'tool.dmg'),
                               ('logs_temp', 'a.log'), ('online_video_cache', 'v.vdat'), ('thumbnails', '.thumbnails'),
                               ('app_external_cache', 'cache'), ('online_video_cache', 'a.m3u8_contents')})
        self.assertFalse(any('chinamworld' in i['path'] or '/QQ/' in i['path'] for i in items))
        self.assertTrue(storage.junk_protected('/sdcard/MIUI/Gallery/cloud/secretAlbum/x'))
        self.assertTrue(storage.junk_protected('/sdcard/DCIM/Camera/IMG_1.jpg'))
        self.assertTrue(storage.junk_protected('/sdcard/Android/data/com.termux/files/a.log'))
        self.assertTrue(storage.junk_protected('/sdcard/Recordings/a.m4a'))
        with self.assertRaisesRegex(ValueError, 'approval'):
            storage.junk_apply(['adb'], ['thumbnails'], {})
        with self.assertRaisesRegex(ValueError, 'Unknown'):
            storage.junk_apply(['adb'], ['nope'], {}, True)

    def test_junk_apply_requires_unchanged_plan(self):
        scan = {'categories': {n: {'plan_id': 'p', 'items': [{'path': '/sdcard/Pictures/.thumbnails', 'bytes': 9}]}
                               for n in storage.JUNK_CATEGORIES}}
        scan['categories']['logs_temp']['items'] = [{'path': "/sdcard/Download/a b'.log", 'bytes': 1},
                                                     {'path': '/sdcard/Download/c.log', 'bytes': 1}]
        calls = []

        def fake_shell(command, script, timeout=300):
            calls.append(script)
            return ('GONE /sdcard/Pictures/.thumbnails\nGONE /sdcard/Download/a b\'.log\n', '', 0)  # c.log truncated

        with patch.object(storage, 'junk_scan', return_value=scan), patch.object(storage, 'shell', side_effect=fake_shell), \
                patch.object(media, 'run', return_value=DF):
            with self.assertRaisesRegex(ValueError, 'changed'):
                storage.junk_apply(['adb'], ['thumbnails'], {'thumbnails': 'old'}, True)
            self.assertEqual(calls, [])
            done = storage.junk_apply(['adb'], ['thumbnails', 'logs_temp'], {'thumbnails': 'p', 'logs_temp': 'p'}, True)
        self.assertEqual(len(calls), 1)
        self.assertIn('rm -rf -- "$p"', calls[0])
        self.assertIn("'/sdcard/Download/a b'\"'\"'.log'", calls[0])
        self.assertEqual((done['deleted'], done['unknown']), (2, 1))

    def test_truncated_scan_output_is_rejected(self):
        self.assertEqual(storage.complete('a\nb\n' + storage.SCAN_END + '\n', 'x'), 'a\nb\n')
        with self.assertRaisesRegex(RuntimeError, 'incomplete'):
            storage.complete('a\nb', 'x')
        script = storage.junk_find_script()
        self.assertTrue(script.endswith("echo '" + storage.SCAN_END + "'"))
        self.assertIn("-path '*/com.tencent.mm'", script)
        self.assertIn("-path '*/MIUI/Gallery/cloud/secretAlbum'", script)
        if shutil.which('sh'):
            out = subprocess.run(['sh', '-c', 'echo ' + shlex.quote(storage.SCAN_END)],
                                 capture_output=True, text=True).stdout
            self.assertEqual(out.strip(), storage.SCAN_END)

    def test_trash_purge_only_removes_matching_archived_copies(self):
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / 'Screenshot_1.jpg'
            local.write_bytes(b'shot')
            sha = hashlib.sha256(b'shot').hexdigest()
            receipt = Path(d) / 'phone-delete-receipt-x.json'
            receipt.write_text(json.dumps({'schema': 1, 'plan_id': 'x', 'records': [
                {'path': '/sdcard/DCIM/Screenshots/Screenshot_1.jpg', 'bytes': 4, 'sha256': sha, 'local_path': str(local)}]}))
            trash = storage.GALLERY_TRASH
            listing = '.\n..\n.Screenshot_1.jpg\n..Screenshot_1.jpg\n.other.jpg\n'
            calls = []

            def fake_shell(command, script, timeout=300):
                if script.startswith('ls -a'):
                    return (listing, '', 0)
                calls.append(script)
                return (f'GONE {trash}/.Screenshot_1.jpg\n', '', 0)

            hashes = {f'{trash}/.Screenshot_1.jpg': sha, f'{trash}/..Screenshot_1.jpg': '0' * 64}
            with patch.object(storage, 'shell', side_effect=fake_shell), patch.object(media, 'run', return_value=DF), \
                    patch.object(media, 'hashes', side_effect=lambda c, paths: {p: hashes[p] for p in paths}):
                preview = storage.trash_purge(['adb'], [str(receipt)])
                self.assertEqual((preview['count'], preview['applied']), (1, False))
                self.assertEqual(calls, [])
                with self.assertRaisesRegex(ValueError, 'changed'):
                    storage.trash_purge(['adb'], [str(receipt)], 'old', True)
                done = storage.trash_purge(['adb'], [str(receipt)], preview['plan_id'], True)
            self.assertEqual(done['deleted'], 1)
            self.assertEqual(len(calls), 1)
            self.assertNotIn('..Screenshot_1.jpg', calls[0])
            self.assertNotIn('other', calls[0])
            local.write_bytes(b'changed')
            with patch.object(storage, 'shell', side_effect=fake_shell):
                with self.assertRaisesRegex(ValueError, 'Archive copy'):
                    storage.trash_purge(['adb'], [str(receipt)])


class PolicyTests(unittest.TestCase):
    def test_policy_file_extends_and_replaces_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'policy.json'
            path.write_text(json.dumps({
                'extra_protected_packages': ['com.example.notes'],
                'extra_protected_package_regex': r'\.authenticator$',
                'uninstall_guard': ['com.example.remote'],
                'extra_protected_dir_names': ['NotesVault'],
                'extra_protected_prefixes': ['/sdcard/Documents/Vault'],
            }))
            with patch.dict(os.environ, {'ADBKIT_STORAGE_POLICY': str(path)}):
                policy = storage.current_policy()
                self.assertTrue(storage.protected('com.example.notes'))
                self.assertTrue(storage.protected('com.google.android.apps.authenticator'))
                self.assertTrue(storage.protected('com.tencent.mm'))  # defaults kept
                self.assertTrue(storage.protected('com.example.remote', uninstall=True))
                self.assertFalse(storage.protected('com.termux', uninstall=True))  # replaced
                self.assertTrue(storage.junk_protected('/sdcard/Documents/NotesVault/a.md'))
                self.assertTrue(storage.junk_protected('/sdcard/Documents/Vault/x.log'))
                self.assertIn("-path '*/NotesVault'", storage.junk_find_script())
                self.assertEqual(policy.to_json()['uninstall_guard'], ['com.example.remote'])
            self.assertFalse(storage.protected('com.example.notes'))

    def test_invalid_or_missing_policy_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'policy.json'
            for body in ({'protect_everything': True}, {'protected_packages': 'com.x'},
                         {'protected_package_regex': '('}, []):
                path.write_text(json.dumps(body))
                with self.subTest(body=body), patch.dict(os.environ, {'ADBKIT_STORAGE_POLICY': str(path)}), \
                        self.assertRaises(Exception):
                    storage.current_policy()
            with patch.dict(os.environ, {'ADBKIT_STORAGE_POLICY': str(Path(d) / 'missing.json')}):
                with self.assertRaisesRegex(ValueError, 'not found'):
                    storage.current_policy()

    def test_default_policy_without_file(self):
        self.assertIs(storage.current_policy(), storage.DEFAULT_POLICY)
        self.assertTrue(storage.policy_path().name == 'storage-policy.json')


if __name__ == '__main__':
    unittest.main()
