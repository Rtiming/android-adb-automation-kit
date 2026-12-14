import contextlib
import io
import json
import unittest
from unittest import mock

from android_adb_kit import text as android_text
from android_adb_kit import ui


class AndroidTextTests(unittest.TestCase):
    package = "com.example.app"
    command = ["adb", "-s", "phone"]
    value = "测试：https://example.org?a=1&b=2"

    def setUp(self):
        self.device = mock.MagicMock()
        self.candidates = self.device.return_value
        self.candidates.count = 2
        self.field = self.candidates.__getitem__.return_value
        self.field.info = {"enabled": True}
        self.field.get_text.return_value = self.value

    def run_cli(self, foreground=None):
        output = io.StringIO()
        stream = io.TextIOWrapper(io.BytesIO(self.value.encode()), encoding="utf-8")
        with mock.patch("sys.stdin", stream), contextlib.redirect_stdout(output), \
                mock.patch.object(android_text, "foreground_packages",
                                  side_effect=foreground or [{self.package}] * 3), \
                mock.patch.object(android_text, "connect", return_value=self.device):
            status = android_text.main(self.command, [
                "--package", self.package, "--field", "2", "--expect-fields", "2",
            ])
        return status, output.getvalue()

    def test_verified_write_uses_second_field_and_redacts_receipt(self):
        status, output = self.run_cli()
        self.assertEqual(status, 0)
        self.candidates.__getitem__.assert_called_once_with(1)
        self.field.set_text.assert_called_once_with(self.value)
        self.assertIn('"verified": true', output)
        self.assertNotIn(self.value, output)

    def test_wrong_count_or_foreground_never_writes(self):
        self.candidates.count = 3
        with self.assertRaisesRegex(ValueError, "3"):
            self.run_cli()
        self.candidates.count = 2
        with self.assertRaisesRegex(RuntimeError, "left the foreground"):
            self.run_cli([{self.package}, {"another.app"}])
        self.field.set_text.assert_not_called()

    def test_multi_window_keeps_matching_package_eligible(self):
        status, _ = self.run_cli([{self.package, 'other.app'}] * 3)
        self.assertEqual(status, 0)
        self.field.set_text.assert_called_once_with(self.value)

    def test_foreground_filter_runs_on_device_and_reads_multiple_displays(self):
        fixture = (b'  topResumedActivity=ActivityRecord{aa u0 com.one/.Main}\n'
                   b'  mResumedActivity: ActivityRecord{bb u10 com.two/.Main}\n'
                   b'  mLastPausedActivity: ActivityRecord{cc u0 com.paused/.Main}\n'
                   b'  ResumedActivity: ActivityRecord{dd u0 com.three/.Main}\n')
        with mock.patch.object(android_text, 'run', return_value=fixture) as run:
            self.assertEqual(android_text.foreground_packages(self.command),
                             {'com.one', 'com.two', 'com.three'})
            self.assertIn('grep -E', run.call_args.args[1][1])

    def test_readback_mismatch_is_reported_without_text(self):
        self.field.get_text.return_value = "altered"
        status, output = self.run_cli()
        self.assertEqual(status, 1)
        self.assertIn('"verified": false', output)
        self.assertNotIn("altered", output)
        self.assertNotIn(self.value, output)

    def test_missing_uiautomator2_has_install_hint(self):
        with mock.patch.dict('sys.modules', {'uiautomator2': None}):
            with self.assertRaisesRegex(RuntimeError, r'\[ui\]'):
                android_text.connect(['adb', '-s', 'phone'])


DUMP = b'''<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node text="Settings" content-desc="" resource-id="com.example.app:id/title" class="android.widget.TextView"
 package="com.example.app" clickable="true" enabled="true" checked="false" selected="false" bounds="[0,100][200,200]"/>
<node text="hunter2" resource-id="com.example.app:id/pw" class="android.widget.EditText" password="true"
 package="com.example.app" clickable="true" enabled="true" checked="false" selected="false" bounds="[0,300][400,400]"/>
<node text="" content-desc="Wi-Fi" resource-id="" class="android.widget.Switch" package="com.example.app"
 clickable="true" enabled="true" checked="false" selected="false" bounds="[0,500][800,600]"/>
<node text="Passcode: 123456" content-desc="" resource-id="" class="android.view.View" package="com.example.app"
 clickable="false" enabled="false" checked="false" selected="false" bounds="[0,700][800,800]"/>
<node text="Other" class="android.widget.TextView" package="com.other" enabled="true" bounds="[0,0][1,1]"/>
</hierarchy>'''


class UiTests(unittest.TestCase):
    def fake_run(self, calls, data):
        def run(command, tail):
            calls.append(tail)
            return data if tail[:2] == ['shell', '-T'] else b''
        return run

    def test_snapshot_is_scoped_redacted_and_requires_end_marker(self):
        calls = []
        with mock.patch.object(ui, 'run', side_effect=self.fake_run(calls, DUMP + ui.MARKER)):
            nodes = ui.snapshot(['adb', '-s', 'x'], 'com.example.app')
        self.assertEqual(len(nodes), 4)
        self.assertEqual(nodes[1]['text'], '[private]')
        self.assertEqual(nodes[3]["text"], "Passcode: [private]")
        self.assertNotIn('hunter2', json.dumps(nodes))
        script = calls[0][2]
        self.assertIn('uiautomator dump /data/local/tmp/adbkit-ui-', script)
        self.assertIn("trap 'rm -f", script)
        with mock.patch.object(ui, 'run', return_value=DUMP):
            with self.assertRaisesRegex(RuntimeError, 'fresh snapshot'):
                ui.snapshot(['adb'], 'com.example.app')
        with mock.patch.object(ui, 'run', return_value=DUMP + ui.MARKER):
            with self.assertRaisesRegex(RuntimeError, 'not present'):
                ui.snapshot(['adb'], 'com.absent')

    def test_tap_needs_one_exact_enabled_match(self):
        calls = []
        with mock.patch.object(ui, 'run', side_effect=self.fake_run(calls, DUMP + ui.MARKER)):
            receipt = ui.tap(['adb'], 'com.example.app', text='Settings')
            self.assertEqual((receipt['x'], receipt['y']), (100, 150))
            self.assertEqual(calls[-1], ['shell', 'input', 'tap', '100', '150'])
            # Switch rows are tapped near their right edge.
            self.assertEqual(ui.tap(['adb'], 'com.example.app', desc='Wi-Fi')['x'], 750)
            for selector in ({'text': 'Sett'}, {"text": "Passcode: [private]"}, {'text': 'Settings', 'desc': 'x'}):
                with self.subTest(selector=selector), self.assertRaisesRegex(ValueError, 'exactly one'):
                    ui.tap(['adb'], 'com.example.app', **selector)
            with self.assertRaisesRegex(ValueError, 'selector'):
                ui.tap(['adb'], 'com.example.app')
        self.assertEqual(sum(1 for c in calls if c[:2] == ['shell', 'input']), 2)


if __name__ == "__main__":
    unittest.main()
