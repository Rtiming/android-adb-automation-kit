import contextlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from android_adb_kit import cli
from android_adb_kit import registry
from android_adb_kit import resolver as device_resolver
from android_adb_kit import wireless


def write_record(name, hw, **fields):
    registry.merge(name, hw, **fields)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'devices.json'
        env = mock.patch.dict(os.environ, {'ADBKIT_DEVICES': str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def test_default_path_is_user_config_dir(self):
        with mock.patch.dict(os.environ, {'ADBKIT_CONFIG_DIR': '/fixture/cfg'}):
            os.environ.pop('ADBKIT_DEVICES')
            self.assertEqual(registry.profile_path(), Path('/fixture/cfg') / 'devices.json')
            os.environ.pop('ADBKIT_CONFIG_DIR')
            if os.name != 'nt':
                with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': '/fixture/xdg'}):
                    self.assertEqual(registry.profile_path(), Path('/fixture/xdg/android-adb-kit/devices.json'))
                os.environ.pop('XDG_CONFIG_HOME', None)
                self.assertEqual(registry.profile_path(), Path.home() / '.config/android-adb-kit/devices.json')

    def test_v1_read_and_update_keep_legacy_name_and_fields(self):
        old = {'schema_version': 1, 'devices': {'Tablet_1': {
            'hardware_serial': 'tablet1234', 'model': 'Old',
            'service': 'adb-tablet1234-guid', 'last_endpoint': '192.0.2.20:40100'}}}
        self.path.write_text(json.dumps(old))
        self.path.chmod(0o600)
        self.assertEqual(registry.load()['Tablet_1']['adb']['service'], 'adb-tablet1234-guid')
        self.assertEqual(json.loads(self.path.read_text()), old)
        with self.assertRaisesRegex(ValueError, 'a-z0-9'):
            registry.merge('Tablet_2', 'other1234')
        registry.merge('Tablet_1', 'tablet1234', adb={'usb': 'tablet1234'})
        self.assertEqual(json.loads(self.path.read_text())['schema_version'], 2)
        self.assertEqual(registry.load()['Tablet_1']['adb'], {
            'usb': 'tablet1234', 'service': 'adb-tablet1234-guid', 'last_endpoint': '192.0.2.20:40100'})

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_shared_or_foreign_registry_is_refused(self):
        registry.merge('phone', 'phone1234')
        self.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, '0600'):
            registry.load()

    def test_concurrent_processes_merge_new_records_and_distinct_fields(self):
        registry.merge('phone', 'phone1234', kind='phone', aliases=['lab-phone'])
        ctx = multiprocessing.get_context('spawn')
        updates = [('tablet', 'tablet1234', {'kind': 'tablet'}),
                   ('phone', 'phone1234', {'adb': {'last_endpoint': '192.0.2.20:40100'}}),
                   ('phone', 'phone1234', {'notes': {'owner': 'lab'}})]
        writers = [ctx.Process(target=write_record, args=(name, hw), kwargs=fields)
                   for name, hw, fields in updates]
        for process in writers:
            process.start()
        for process in writers:
            process.join(30)
            if process.is_alive():
                process.terminate()
                process.join()
            self.assertEqual(process.exitcode, 0)
        values = registry.load()
        self.assertEqual(values['tablet']['kind'], 'tablet')
        self.assertEqual(values['phone']['aliases'], ['lab-phone'])
        self.assertEqual(values['phone']['adb']['last_endpoint'], '192.0.2.20:40100')
        self.assertEqual(values['phone']['notes'], {'owner': 'lab'})

    def test_lookup_by_alias_and_ambiguity(self):
        registry.merge('phone', 'phone1234', aliases=['shared', 'lab-phone'])
        registry.merge('tablet', 'tablet1234', aliases=['shared'])
        values = registry.load()
        self.assertEqual(registry.lookup(values, 'profile:lab-phone')[0], 'phone')
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            registry.lookup(values, 'shared')
        with self.assertRaisesRegex(ValueError, 'wireless remember'):
            registry.lookup(values, 'missing')

    def test_two_wireless_profiles_filter_foreign_mdns_and_pin(self):
        hw = ['phone1234', 'tablet1234']
        serials = [f'adb-{value}-guid._adb-tls-connect._tcp' for value in hw]
        registry.merge('phone', hw[0], aliases=['lab-phone'])
        registry.merge('tablet', hw[1])
        devices = 'List of devices attached\n' + '\n'.join(
            f'{serial} device transport_id:{index}' for index, serial in enumerate(serials, 11))
        responses = [subprocess.CompletedProcess([], 0, out, '') for out in (devices, hw[1], devices, hw[0])]
        with mock.patch.object(subprocess, 'run', side_effect=responses) as run:
            tablet = device_resolver.resolve('tablet', binary='fake-adb', connect=False)
            phone = device_resolver.resolve('lab-phone', binary='fake-adb', connect=False)
        self.assertEqual((tablet['transport_id'], phone['transport_id']), (12, 11))
        self.assertEqual(phone['device'], 'phone')
        self.assertEqual([tuple(call.args[0][1:3]) for call in run.call_args_list],
                         [('devices', '-l'), ('-t', '12'), ('devices', '-l'), ('-t', '11')])

    def test_profile_without_transport_id_fails_before_device_command(self):
        registry.merge('phone', 'phone1234')
        with mock.patch.object(wireless, 'run', return_value='phone1234 device\n') as run:
            with self.assertRaisesRegex(RuntimeError, 'transport_id'):
                device_resolver.resolve('phone', binary='fake-adb', connect=False)
        run.assert_called_once_with('fake-adb', 'devices', '-l')

    def test_reconnect_reenumerates_and_checks_new_transport_id(self):
        service = 'adb-phone1234-guid'
        address = '192.0.2.20:40100'
        registry.merge('phone', 'phone1234', adb={'service': service})
        outputs = ['', f'{service} _adb-tls-connect._tcp {address}',
                   'connected', f'{address} device transport_id:31', 'phone1234']
        responses = [subprocess.CompletedProcess([], 0, value, '') for value in outputs]
        with mock.patch.object(subprocess, 'run', side_effect=responses) as run, \
                mock.patch.object(wireless.sys, 'platform', 'linux'):
            result = device_resolver.resolve('phone', binary='fake-adb')
        self.assertEqual(result['transport_id'], 31)
        self.assertTrue(result['reconnected'])
        self.assertEqual(run.call_args.args[0], ['fake-adb', '-t', '31', 'shell', 'getprop', 'ro.serialno'])
        self.assertEqual(registry.load()['phone']['adb']['last_endpoint'], address)

    def test_remember_usb_preserves_wireless_and_custom_fields(self):
        registry.merge('phone', 'phone1234', kind='phone', aliases=['lab-phone'],
                       adb={'last_endpoint': '192.0.2.20:40100', 'service': 'adb-phone1234-guid'},
                       notes={'location': 'bench-2'})
        outputs = ['phone1234 device transport_id:31', 'phone1234', 'Fixture Phone']
        responses = [subprocess.CompletedProcess([], 0, value, '') for value in outputs]
        with mock.patch.object(subprocess, 'run', side_effect=responses) as run:
            wireless.remember('fake-adb', 'phone', 'phone1234')
        self.assertEqual(run.call_count, 3)
        result = registry.load()['phone']
        self.assertEqual(result['model'], 'Fixture Phone')
        self.assertEqual(result['adb'], {'usb': 'phone1234', 'last_endpoint': '192.0.2.20:40100',
                                         'service': 'adb-phone1234-guid'})
        self.assertEqual(result['aliases'], ['lab-phone'])
        self.assertEqual(result['notes'], {'location': 'bench-2'})

    def test_named_command_uses_pinned_transport_instead_of_serial(self):
        registry.merge('phone', 'phone1234')
        with mock.patch.object(cli, 'adb_binary', return_value='fake-adb'), \
             mock.patch.object(subprocess, 'run', side_effect=[
                 subprocess.CompletedProcess([], 0, 'phone1234 device transport_id:17\n', ''),
                 subprocess.CompletedProcess([], 0, 'phone1234', ''),
                 subprocess.CompletedProcess([], 0)]) as run:
            self.assertEqual(cli.main(['--device', 'phone', 'shell', 'id']), 0)
        self.assertEqual(run.call_args.args[0], ['fake-adb', '-t', '17', 'shell', 'id'])

    def test_wireless_management_rejects_global_device(self):
        with mock.patch.object(cli, 'adb_binary', return_value='fake-adb'), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['--device', 'phone', 'wireless', 'devices'])


if __name__ == '__main__':
    unittest.main()
