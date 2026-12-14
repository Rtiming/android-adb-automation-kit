import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from android_adb_kit import cli
from android_adb_kit import media as android_media
from android_adb_kit import wireless


HW = 'phone1234'
SERVICE = 'adb-phone1234-guid'
ALIAS = SERVICE + '._adb-tls-connect._tcp'
OLD = '192.0.2.20:40100'
NEW = '192.0.2.20:40200'


class WirelessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {'ADBKIT_DEVICES': str(Path(self.tmp.name) / 'devices.json')})
        env.start()
        self.addCleanup(env.stop)
        wireless.save_profiles({'phone': {'hardware_serial': HW, 'service': SERVICE, 'last_endpoint': OLD}})

    def test_aliases_group_by_hardware_and_usb_is_preferred(self):
        rows = [{'serial': s, 'state': 'device', 'details': ''} for s in [OLD, ALIAS, HW, 'otherUSB']]
        with mock.patch.object(wireless, 'transports', return_value=rows), \
             mock.patch.object(wireless, 'identity', side_effect=lambda _b, s: 'otherUSB' if s == 'otherUSB' else HW):
            devices = wireless.inventory('adb')['devices']
            self.assertEqual(len(devices), 2)
            self.assertEqual(devices[0]['serial'], 'profile:phone')
            self.assertEqual(devices[0]['transports'][0]['serial'], HW)
            self.assertEqual(wireless.resolve('adb', 'phone')['serial'], HW)

    def test_transport_rows_parse_state_and_transport_id(self):
        output = ('List of devices attached\n'
                  f'{HW}  device usb:1-1 product:x model:Fixture device:x transport_id:3\n'
                  f'{OLD} unauthorized transport_id:4\n* daemon started successfully\n')
        with mock.patch.object(wireless, 'run', return_value=output):
            rows = wireless.transports('adb')
        self.assertEqual([(r['serial'], r['state'], r.get('transport_id')) for r in rows],
                         [(HW, 'device', 3), (OLD, 'unauthorized', 4)])

    def test_port_change_is_discovered_and_verified_before_use(self):
        services = [{'service': SERVICE, 'type': '_adb-tls-connect._tcp', 'endpoint': NEW},
                    {'service': 'other', 'type': '_adb-tls-connect._tcp', 'endpoint': '192.0.2.99:41000'},
                    {'service': SERVICE, 'type': '_adb-tls-pairing._tcp', 'endpoint': '192.0.2.20:42000'}]
        with mock.patch.object(wireless, 'transports', return_value=[]), \
             mock.patch.object(wireless, 'discover', return_value=services), \
             mock.patch.object(wireless, 'run', return_value='connected') as run, \
             mock.patch.object(wireless, 'identity', return_value=HW):
            result = wireless.resolve('adb', 'phone')
        self.assertEqual(result['serial'], NEW)
        self.assertTrue(result['reconnected'])
        run.assert_called_once_with('adb', 'connect', NEW)
        self.assertEqual(wireless.profiles()['phone']['last_endpoint'], NEW)

    def test_grouping_preserves_explicit_alias_and_other_devices(self):
        with mock.patch.object(wireless, 'identity', return_value=HW):
            groups = wireless.canonical_online('adb', [OLD, ALIAS, HW, 'otherUSB'], explicit=OLD)
        self.assertEqual(groups, [{'serial': OLD, 'hardware_serial': HW},
                                  {'serial': 'otherUSB', 'hardware_serial': 'otherUSB'}])

    def test_wrong_phone_at_old_ip_is_never_selected(self):
        with mock.patch.object(wireless, 'transports', return_value=[]), \
             mock.patch.object(wireless, 'discover', return_value=[]), \
             mock.patch.object(wireless, 'run', return_value='connected') as run, \
             mock.patch.object(wireless, 'identity', return_value='different-phone'):
            with self.assertRaisesRegex(RuntimeError, 'another device'):
                wireless.resolve('adb', 'phone')
        run.assert_called_once_with('adb', 'connect', OLD)
        self.assertEqual(wireless.profiles()['phone']['hardware_serial'], HW)

    def test_offline_resolve_is_read_only_and_never_falls_back(self):
        rows = [{'serial': 'otherUSB', 'state': 'device', 'details': ''}]
        with mock.patch.object(wireless, 'transports', return_value=rows), \
             mock.patch.object(wireless, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                wireless.resolve('adb', 'phone', connect=False)
            run.assert_not_called()

    def test_failed_connection_requires_action_without_killing_shared_server(self):
        with mock.patch.object(wireless, 'transports', return_value=[]), \
             mock.patch.object(wireless, 'discover', return_value=[]), \
             mock.patch.object(wireless, 'run', return_value='failed to connect') as run, \
             mock.patch.object(wireless, 'identity', side_effect=RuntimeError('offline')):
            with self.assertRaisesRegex(RuntimeError, 're-pair'):
                wireless.resolve('adb', 'phone')
        run.assert_called_once_with('adb', 'connect', OLD)

    def test_pair_code_is_stdin_only_and_redacted_on_failure(self):
        with mock.patch.object(wireless.subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 1, '', '123456')) as run:
            with self.assertRaises(RuntimeError) as error:
                wireless.run('adb', 'pair', NEW, input_text='123456\n')
        self.assertNotIn('123456', str(error.exception))
        self.assertEqual(run.call_args.args[0], ['adb', 'pair', NEW])
        self.assertEqual(run.call_args.kwargs['input'], '123456\n')
        self.assertNotIn('123456', wireless.profile_path().read_text())

    def test_pair_validates_code_and_confirmation(self):
        with mock.patch.object(wireless, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'six digits'):
                wireless.pair('adb', NEW, '12345')
            run.assert_not_called()
        with mock.patch.object(wireless, 'run', return_value='Successfully paired to 192.0.2.20:40200'):
            self.assertEqual(wireless.pair('adb', NEW, '654321')['status'], 'paired')
        with mock.patch.object(wireless, 'run', return_value='something else'):
            with self.assertRaisesRegex(RuntimeError, 'not confirmed'):
                wireless.pair('adb', NEW, '654321')

    def test_profiles_are_private_and_cannot_rebind_an_existing_name(self):
        if os.name != 'nt':
            self.assertEqual(wireless.profile_path().stat().st_mode & 0o777, 0o600)
        rows = [{'serial': NEW, 'state': 'device', 'transport_id': 21}]
        with mock.patch.object(wireless, 'transports', return_value=rows), \
             mock.patch.object(wireless, 'identity', return_value='other-phone'):
            with self.assertRaisesRegex(ValueError, 'another device'):
                wireless.remember('adb', 'phone', NEW)

    def test_discovery_parses_connect_and_pair_ports_separately(self):
        output = f'List of discovered mdns services\n{SERVICE} _adb-tls-connect._tcp. {NEW}\n' + \
                 f'{SERVICE} _adb-tls-pairing._tcp {OLD}\nforeign _http._tcp 192.0.2.2:80\n'
        with mock.patch.object(wireless, 'run', return_value=output):
            self.assertEqual([r['type'] for r in wireless.discover('adb', include_bonjour=False)],
                             ['_adb-tls-connect._tcp', '_adb-tls-pairing._tcp'])
        for value in ['host:5555', '-s evil', '192.0.2.1:65536', '0.0.0.0:12', '::1:5555']:
            with self.assertRaises(ValueError):
                wireless.endpoint(value)
        self.assertEqual(wireless.endpoint('[::1]:5555'), '[::1]:5555')

    def test_bonjour_parsers_and_fallback_discovery(self):
        browse = (
            'Timestamp     A/R Flags if Domain Service Type Instance Name\n'
            f'12:00:00.000  Add     2 14 local. _adb-tls-connect._tcp. {SERVICE}\n'
            '12:00:00.001  Add     2 14 local. _adb-tls-connect._tcp. foreign-printer\n'
        )
        lookup = f'12:00:00.002  {SERVICE}._adb-tls-connect._tcp.local. can be reached at Android.local.:40200 (interface 14)\n'
        addr = (
            '12:00:00.003  Add     2 14 Android.local. 127.0.0.1\n'
            '12:00:00.004  Add     2 14 Android.local. 192.0.2.20\n'
        )
        self.assertEqual(wireless.parse_bonjour_browse(browse), [SERVICE])
        self.assertEqual(wireless.parse_bonjour_lookup(lookup), ('Android.local.', 40200))
        self.assertEqual(wireless.parse_bonjour_ipv4(addr), '192.0.2.20')

        with mock.patch.object(wireless.sys, 'platform', 'darwin'), \
             mock.patch.object(wireless, 'run', return_value='List of discovered mdns services\n'), \
             mock.patch.object(wireless, '_run_dns_sd', side_effect=[browse, lookup, addr]):
            found = wireless.discover('adb')
        self.assertEqual(found, [{'service': SERVICE, 'type': '_adb-tls-connect._tcp',
                                  'endpoint': NEW, 'source': 'bonjour'}])

    def test_named_device_executes_write_once_even_on_failure(self):
        with mock.patch.object(cli, 'adb_binary', return_value='adb'), \
             mock.patch.object(wireless, 'resolve', return_value={'serial': NEW}), \
             mock.patch.object(cli.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)) as run:
            self.assertEqual(cli.main(['--device', 'phone', 'shell', 'input', 'tap', '10', '20']), 1)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['adb', '-s', NEW, 'shell', 'input', 'tap', '10', '20'])

    def test_profile_media_manifest_keeps_stable_identity(self):
        with mock.patch.object(cli, 'adb_binary', return_value='adb'), \
             mock.patch.object(wireless, 'resolve', return_value={'serial': NEW}), \
             mock.patch.object(android_media, 'main', return_value=0) as media:
            cli.main(['--device', 'phone', 'media-list', '--kind', 'recordings'])
        target, logical = media.call_args.args[:2]
        self.assertEqual((target.command(), logical), (['adb', '-s', NEW], 'profile:phone'))

    def test_profile_does_not_mutate_server_or_connections(self):
        for tail in [['--via', 'remote', 'shell', 'id'], ['kill-server'], ['tcpip', '5555'], ['connect', OLD]]:
            with self.subTest(tail=tail), mock.patch.object(cli, 'adb_binary', return_value='adb'), \
                 mock.patch.object(wireless, 'resolve') as resolve, \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(['--device', 'phone', *tail])
            resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
