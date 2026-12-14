"""MCP tool routing and concurrency contract; only temporary data and stand-ins."""
import asyncio
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import pytest

pytest.importorskip('mcp')

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

from android_adb_kit import mcp_server as server  # noqa: E402
from android_adb_kit import registry  # noqa: E402

FAKE_ADB = Path(__file__).with_name('fixtures') / 'fake_adb.py'


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_schema_lists_only_adb_tools(self):
        tools = {tool.name for tool in await server.mcp.list_tools()}
        self.assertEqual(tools, {'phone_devices', 'devices_status', 'phone_wireless', 'phone_screenshot', 'phone_ui',
                                 'phone_ui_tap', 'phone_media_list', 'phone_media_pull', 'phone_media_preview',
                                 'phone_storage'})

    def test_profile_serial_gets_the_verified_transport(self):
        receipt = {'serial': '192.0.2.30:5555', 'transport_id': 11, 'hardware_serial': 'tablet123'}
        with patch.object(server, 'adb_binary', return_value='fixture-adb'), \
             patch.object(server, 'resolve', return_value=receipt) as resolve:
            target = server.command('profile:tablet')
            resolve.assert_called_once_with('profile:tablet', binary='fixture-adb')
        self.assertEqual(target.command(), ['fixture-adb', '-t', '11'])
        self.assertEqual(target.hardware_serial, 'tablet123')
        with self.assertRaisesRegex(ValueError, 'phone_devices'):
            server.command('-s')

    async def test_status_keeps_offline_and_unverified_profiles(self):
        profiles = {
            'phone': dict(hardware_serial='phone123', adb={'usb': 'phone123'}, kind='phone', model='Phone'),
            'tablet': dict(hardware_serial='tablet123', adb={}, kind='tablet', model='Tablet'),
            'spare': dict(hardware_serial='spare123', adb={}, kind='tablet', model='Spare'),
        }
        groups = [{'profiles': ['tablet'], 'hardware_serial': 'tablet123', 'transports': []},
                  {'profiles': [], 'hardware_serial': None,
                   'transports': [{'serial': 'phone123', 'state': 'unauthorized'}]}]
        with patch.object(server.device_registry, 'load', return_value=profiles), \
             patch.object(server, 'adb_inventory', return_value={'devices': groups}):
            result = await server.devices_status()
        devices = {row['device']: row for row in result['devices']}
        self.assertEqual(devices['phone']['adb']['state'], 'unverified')
        self.assertEqual(devices['spare']['adb']['state'], 'offline')
        self.assertEqual(devices['tablet']['adb']['state'], 'device')
        with patch.object(server.device_registry, 'load', return_value=profiles), \
             patch.object(server, 'adb_inventory', side_effect=RuntimeError('adb missing')):
            result = await server.devices_status()
        self.assertEqual({row['adb']['state'] for row in result['devices']}, {'unknown'})
        self.assertTrue(result['adb_error'])

    async def test_legacy_transport_rechecks_identity_after_waiting(self):
        prior = server.AdbTarget('192.0.2.30:5555', binary='fixture-adb', hardware_serial='tablet123')
        next_target = server.AdbTarget('192.0.2.30:5555', binary='fixture-adb', hardware_serial='phone123')
        with patch.object(server.android_wireless, 'transports',
                          return_value=[{'serial': '192.0.2.30:5555', 'state': 'device'}]), \
             patch.object(server, 'command', side_effect=[prior, next_target]), \
             patch.object(server.android_storage, 'report') as report:
            with self.assertRaisesRegex(RuntimeError, 'identity changed'):
                await server.phone_storage('192.0.2.30:5555', 'report', report_path='fixture.json')
            report.assert_not_called()

    async def test_offline_serial_is_refused_before_any_operation(self):
        with patch.object(server.android_wireless, 'transports', return_value=[]), \
             patch.object(server, 'command', return_value=server.AdbTarget('x', binary='fixture-adb')), \
             patch.object(server.screen, 'screenshot') as shot:
            with self.assertRaisesRegex(RuntimeError, 'not online'):
                await server.phone_screenshot('x', 'shot.png')
        shot.assert_not_called()

    async def test_long_task_serializes_its_device_and_leaves_other_tools_responsive(self):
        started = threading.Event()
        release = threading.Event()
        same_device_started = threading.Event()
        loop_thread = threading.get_ident()

        def long_scan(adb):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            started.set()
            self.assertTrue(release.wait(5))
            return {'records': []}

        def inventory(adb, *args):
            if adb.hardware_serial == 'tablet123':
                same_device_started.set()
            return {'records': []}

        def target(serial):
            selected = serial.removeprefix('profile:')
            return server.AdbTarget(selected, 7, binary='fixture-adb', hardware_serial=selected + '123')

        def listing(serial):
            return server.phone_media_list(serial, 'images', '2026-11-01', '2026-11-02')

        profiles = {name: {'hardware_serial': name + '123', 'aliases': []} for name in ('tablet', 'phone')}
        with patch.object(server.device_registry, 'load', return_value=profiles), \
             patch.object(server.android_storage, 'junk_scan', side_effect=long_scan), \
             patch.object(server.android_storage, 'junk_summary', return_value={}), \
             patch.object(server.android_media, 'write_json'), \
             patch.object(server.android_media, 'inventory', side_effect=inventory), \
             patch.object(server.android_wireless, 'discover', return_value=[]), \
             patch.object(server.android_wireless, 'transports',
                          return_value=[{'serial': 'tablet', 'state': 'device', 'transport_id': 7}]), \
             patch.object(server, 'command', side_effect=target):
            long = asyncio.create_task(server.phone_storage('profile:tablet', 'junk_scan', report_path='fixture.json'))
            same = None
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                same = asyncio.create_task(listing('tablet'))
                await asyncio.wait_for(listing('profile:phone'), 2)
                await asyncio.wait_for(server.phone_wireless('discover'), 2)
                self.assertFalse(same_device_started.is_set())
                self.assertFalse(long.done())
            finally:
                release.set()
                await asyncio.wait_for(long, 2)
                if same is not None:
                    await asyncio.wait_for(same, 2)
        self.assertTrue(same_device_started.is_set())

    @unittest.skipIf(os.name == 'nt', 'the fake adb shim is a POSIX script')
    async def test_stdio_server_with_fake_adb(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shim = root / 'adb'
            shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_ADB}" "$@"\n')
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
            devices = root / 'devices.json'
            with patch.dict(os.environ, {'ADBKIT_DEVICES': str(devices)}):
                registry.merge('phone', 'phone1234', kind='phone', adb={'usb': 'phone1234'})
                registry.merge('tablet', 'tablet1234', kind='tablet', adb={'last_endpoint': '192.0.2.30:5555'})
            env = {key: value for key, value in os.environ.items() if not key.startswith('ADBKIT_')}
            env.update(ADB_BIN=str(shim), ADBKIT_DEVICES=str(devices), ADBKIT_CONFIG_DIR=str(root / 'cfg'))
            params = StdioServerParameters(command=sys.executable, args=['-m', 'android_adb_kit.mcp_server'], env=env)
            async with stdio_client(params) as (read, write), ClientSession(read, write) as connection:
                await connection.initialize()
                self.assertIn('devices_status', {t.name for t in (await connection.list_tools()).tools})
                receipt = await connection.call_tool('devices_status')
                self.assertFalse(receipt.isError)
                rows = receipt.structuredContent['devices']
                self.assertEqual({(row['device'], row['adb']['state']) for row in rows},
                                 {('phone', 'device'), ('tablet', 'device')})
                shot = root / 'shot.png'
                receipt = await connection.call_tool('phone_screenshot',
                                                     {'serial': 'profile:tablet', 'destination': str(shot)})
                self.assertFalse(receipt.isError, receipt.content)
                self.assertEqual((receipt.structuredContent['width'], receipt.structuredContent['height']), (2, 1))
                self.assertTrue(shot.read_bytes().startswith(b'\x89PNG'))


if __name__ == '__main__':
    unittest.main()
