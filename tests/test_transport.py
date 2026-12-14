import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType
import unittest
from unittest import mock

from android_adb_kit import media as android_media
from android_adb_kit import transport as adb_transport
from android_adb_kit.text import connect, uia_device
from android_adb_kit.transport import AdbTarget, tcp_address

from _support import bare_env


REFUSED = b'adb: failed to check server version: cannot connect to daemon at tcp:127.0.0.1:5037: Connection refused'
FAILED = subprocess.CompletedProcess([], 1, b'', REFUSED)
OK = subprocess.CompletedProcess([], 0, b'\x00\xff\r\n', b'')


class TransportTests(unittest.TestCase):
    def test_macos_replaces_known_bad_path_adb_with_verified_sdk(self):
        adb_transport._adb_version.cache_clear()
        self.addCleanup(adb_transport._adb_version.cache_clear)
        brew = '/opt/homebrew/bin/adb'
        old_sdk = str(Path('/fixture/sdk') / 'platform-tools' / ('adb.exe' if os.name == 'nt' else 'adb'))
        user_sdk = str(Path.home() / 'Library/Android/sdk/platform-tools/adb')
        versions = {brew: '37.0.1', old_sdk: '36.0.0', user_sdk: '37.0.3'}

        def version(command, **kwargs):
            self.assertEqual(command[1:], ['--version'])
            return subprocess.CompletedProcess(command, 0, f'Version {versions[command[0]]}-123\n', '')

        with mock.patch.object(adb_transport.sys, 'platform', 'darwin'), \
                mock.patch.dict(os.environ, bare_env(ANDROID_HOME='/fixture/sdk'), clear=True), \
                mock.patch.object(adb_transport.shutil, 'which', return_value=brew), \
                mock.patch.object(os.path, 'realpath', side_effect=str), \
                mock.patch.object(Path, 'is_file', autospec=True, side_effect=lambda path: str(path) in versions), \
                mock.patch.object(os, 'access', return_value=True), \
                mock.patch.object(subprocess, 'run', side_effect=version) as run:
            self.assertEqual(adb_transport.adb_binary(), user_sdk)
            self.assertEqual(adb_transport.adb_binary(), user_sdk)
        self.assertEqual([call.args[0][0] for call in run.call_args_list], [brew, old_sdk, user_sdk])

    def test_macos_keeps_original_if_no_fixed_executable(self):
        adb_transport._adb_version.cache_clear()
        self.addCleanup(adb_transport._adb_version.cache_clear)
        original = '/fixture/path/adb'
        with mock.patch.object(adb_transport.sys, 'platform', 'darwin'), \
                mock.patch.dict(os.environ, bare_env(), clear=True), \
                mock.patch.object(adb_transport.shutil, 'which', return_value=original), \
                mock.patch.object(Path, 'is_file', return_value=False), \
                mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, 'Version 37.0.1-123\n', ''
                )) as run:
            self.assertEqual(adb_transport.adb_binary(), original)
        run.assert_called_once()

    def test_explicit_override_and_non_macos_path_skip_version_probe(self):
        with mock.patch.dict(os.environ, bare_env(ADB_BIN='/fixture/explicit'), clear=True), \
                mock.patch.object(subprocess, 'run') as run:
            self.assertEqual(adb_transport.adb_binary(), '/fixture/explicit')
            os.environ.pop('ADB_BIN')
            with mock.patch.object(adb_transport.sys, 'platform', 'linux'), \
                    mock.patch.object(adb_transport.shutil, 'which', return_value='/fixture/path/adb'):
                self.assertEqual(adb_transport.adb_binary(), '/fixture/path/adb')
        run.assert_not_called()

    def test_macos_adb_discovery_without_path_entry(self):
        with mock.patch.dict(os.environ, bare_env(), clear=True), \
                mock.patch.object(adb_transport.sys, 'platform', 'darwin'), \
                mock.patch.object(adb_transport.shutil, 'which', return_value=None), \
                mock.patch.object(Path, 'is_file', return_value=True), \
                mock.patch.object(adb_transport.os, 'access', return_value=True):
            self.assertEqual(adb_transport.adb_binary(), str(Path('/opt/homebrew/bin/adb')))

    def test_missing_adb_has_actionable_error(self):
        with mock.patch.dict(os.environ, bare_env(), clear=True), \
                mock.patch.object(adb_transport.sys, 'platform', 'linux'), \
                mock.patch.object(adb_transport.shutil, 'which', return_value=None), \
                mock.patch.object(Path, 'is_file', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'ADB_BIN'):
                adb_transport.adb_binary()

    def test_host_connect_refusal_retries_once_then_preserves_binary(self):
        target = AdbTarget(binary='fake-adb')
        with mock.patch.object(subprocess, 'run', side_effect=[FAILED, OK]) as run, \
             mock.patch.object(adb_transport.time, 'sleep'):
            result = target.run('devices', '-l')
        self.assertEqual(result.stdout, OK.stdout)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)

    def test_dispatched_unknown_or_pinned_operation_is_never_replayed(self):
        cases = [(AdbTarget(binary='fake-adb'), ('shell', 'input', 'tap', '2', '3'), FAILED),
                 (AdbTarget(binary='fake-adb'), ('devices', '-l'),
                  subprocess.CompletedProcess([], 1, b'partial result', REFUSED)),
                 (AdbTarget('usb', 7, binary='fake-adb'), ('shell', 'id'), FAILED),
                 (AdbTarget(binary='fake-adb'), ('connect', '192.0.2.2:5555'),
                  subprocess.CompletedProcess([], 1, b'', b'adb: connection reset'))]
        for target, args, response in cases:
            with self.subTest(args=args), mock.patch.object(subprocess, 'run', return_value=response) as run:
                self.assertEqual(target.run(*args), response)
                run.assert_called_once()
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('adb', 1)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                AdbTarget(binary='fake-adb').run('devices', '-l', timeout=1)
            run.assert_called_once()

    def test_daemon_down_retries_only_before_execution(self):
        down = subprocess.CompletedProcess([], 1, b'', b'* daemon not running\nadb: cannot connect to daemon')
        ok = subprocess.CompletedProcess([], 0, b'done', b'')
        failed = subprocess.CompletedProcess([], 1, b'', b'rm: Permission denied')
        with mock.patch.object(subprocess, 'run', side_effect=[down, ok]) as r, mock.patch('time.sleep'):
            self.assertEqual(android_media.adb_exec(['adb']).stdout, b'done')
            self.assertEqual(r.call_count, 2)
        with mock.patch.object(subprocess, 'run', side_effect=[failed]) as r, mock.patch('time.sleep'):
            self.assertEqual(android_media.adb_exec(['adb']).returncode, 1)
            self.assertEqual(r.call_count, 1)
        with mock.patch.object(subprocess, 'run', side_effect=[down, down, down]) as r, mock.patch('time.sleep'):
            self.assertEqual(android_media.adb_exec(['adb']).returncode, 1)
            self.assertEqual(r.call_count, 3)

    def test_macos_libusb_default_and_explicit_override(self):
        with mock.patch.object(adb_transport.sys, 'platform', 'darwin'), \
             mock.patch.dict(os.environ, bare_env(), clear=True), \
             mock.patch.object(subprocess, 'run', return_value=OK) as run:
            target = AdbTarget(binary='fake-adb')
            target.run('devices', '-l')
            android_media.run(target, 'exec-out', 'cat', '/fixture')
            os.environ['ADB_LIBUSB'] = '1'
            target.run('devices', '-l')
        self.assertEqual([call.kwargs['env']['ADB_LIBUSB'] for call in run.call_args_list], ['0', '0', '1'])

    def test_server_address_overrides_socket_and_default_preserves_socket(self):
        with mock.patch.dict(os.environ, {'ADB_SERVER_SOCKET': 'tcp:[::1]:15555', 'ANDROID_SERIAL': 'other'}), \
             mock.patch.object(subprocess, 'run', return_value=OK) as run:
            socket_target = AdbTarget(binary='fake-adb')
            socket_target.run('devices', '-l')
            self.assertEqual(tcp_address(), ('::1', 15555))
            remote_target = AdbTarget('usb', 7, server=('127.0.0.1', 14001), binary='fake-adb')
            remote_target.exec_out('screencap', '-p')
            self.assertEqual(tcp_address(remote_target.server), ('127.0.0.1', 14001))
            utils = mock.Mock()
            uia_device(remote_target, utils)
            utils.AdbClient.assert_called_once_with(host='127.0.0.1', port=14001)
            utils.AdbClient.return_value.device.assert_called_once_with(transport_id=7)
        default, remote = run.call_args_list
        self.assertEqual(default.kwargs['env']['ADB_SERVER_SOCKET'], 'tcp:[::1]:15555')
        self.assertNotIn('ADB_SERVER_SOCKET', remote.kwargs['env'])
        self.assertNotIn('ANDROID_SERIAL', remote.kwargs['env'])
        self.assertEqual(remote.args[0], ['fake-adb', '-H', '127.0.0.1', '-P', '14001', '-t', '7',
                                         'exec-out', 'screencap', '-p'])

    def test_from_command_round_trip(self):
        target = AdbTarget.from_command(['adb', '-H', '127.0.0.1', '-P', '5038', '-t', '4'])
        self.assertEqual((target.server, target.transport_id, target.serial), (('127.0.0.1', 5038), 4, None))
        self.assertIs(AdbTarget.from_command(target), target)
        self.assertEqual(AdbTarget.from_command(['adb', '-s', 'x']).command(), ['adb', '-s', 'x'])

    def test_uia_text_does_not_delegate_mutations_to_retrying_backend(self):
        class Device:
            def __init__(self, device):
                self._dev = device
                self._device_server_port = 9008

            def jsonrpc_call(self, method, params, timeout):
                if method in {'setText', 'clearTextField'}:
                    raise AssertionError('write would use retrying implementation')
                return 'read'

        uia = ModuleType('uiautomator2')
        uia.Device = Device
        core = ModuleType('uiautomator2.core')
        core._jsonrpc_call = mock.Mock(side_effect=RuntimeError('response lost'))
        utils = mock.Mock()
        modules = {'uiautomator2': uia, 'uiautomator2.core': core, 'adbutils': utils}
        with mock.patch.dict(sys.modules, modules):
            target = AdbTarget('usb', 7, server=('127.0.0.1', 14001), binary='fake-adb')
            device = connect(target)
            with self.assertRaisesRegex(RuntimeError, 'response lost'):
                device.jsonrpc_call('setText', ['fixture'])
            self.assertEqual(device.jsonrpc_call('exists'), 'read')
        core._jsonrpc_call.assert_called_once()

    def test_hardware_identity_read_once_and_reused_across_capabilities(self):
        with mock.patch.object(subprocess, 'run',
                               return_value=subprocess.CompletedProcess([], 0, 'phone1234\n', '')) as run:
            target = AdbTarget('usb-1', 7, binary='fake-adb')
            self.assertEqual(target.identity(), 'phone1234')
            self.assertEqual(android_media.device_serial(target), 'phone1234')
            verified = AdbTarget.from_profile('fake-adb', {
                'serial': 'usb-2', 'transport_id': 8, 'hardware_serial': 'tablet1234'})
            self.assertEqual(android_media.device_serial(verified), 'tablet1234')
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['fake-adb', '-t', '7', 'shell', 'getprop', 'ro.serialno'])

    def test_invalid_identity_is_refused(self):
        for value in ('unknown\n', '0123456789ABCDEF\n', ''):
            with self.subTest(value=value), mock.patch.object(
                    subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, value, '')):
                with self.assertRaisesRegex(RuntimeError, 'identity'):
                    AdbTarget('usb', binary='fake-adb').identity()


if __name__ == '__main__':
    unittest.main()
