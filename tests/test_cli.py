import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

from android_adb_kit import cli, termux

from _support import bare_env
from test_screen import PNG


class CliTests(unittest.TestCase):
    def test_help_and_version_need_no_adb(self):
        with mock.patch.object(cli, 'adb_binary') as binary:
            for flag in ('--help', '--version'):
                with self.subTest(flag=flag), contextlib.redirect_stdout(io.StringIO()) as out, \
                        self.assertRaises(SystemExit) as code:
                    cli.main([flag])
                self.assertEqual(code.exception.code, 0)
                self.assertIn('adbkit', out.getvalue())
        binary.assert_not_called()

    def test_explicit_serial_overrides_environment_without_devices_probe(self):
        with mock.patch.dict(os.environ, {"ADB_SERIAL": "old"}), \
             mock.patch.object(cli, "adb_binary", return_value="adb"), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(cli.main(["--serial", "selected", "shell", "input", "tap", "10", "20"]), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["adb", "-s", "selected", "shell", "input", "tap", "10", "20"])

    def test_environment_serial_is_used_when_no_flag(self):
        with mock.patch.dict(os.environ, {"ANDROID_SERIAL": "from-env"}), \
             mock.patch.object(cli, "adb_binary", return_value="adb"), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(cli.main(["shell", "id"]), 0)
        self.assertEqual(run.call_args.args[0], ["adb", "-s", "from-env", "shell", "id"])

    def test_no_target_does_not_silently_choose_a_device(self):
        with mock.patch.dict(os.environ, bare_env(), clear=True), \
             mock.patch.object(cli, "adb_binary", return_value="adb"), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as run:
            self.assertEqual(cli.main(["shell", "id"]), 1)
        self.assertEqual(run.call_args.args[0], ["adb", "shell", "id"])

    def test_missing_args_or_extra_screenshot_paths_do_not_invoke_adb(self):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(cli, "adb_binary") as binary:
            self.assertEqual(cli.main([]), 2)
            binary.assert_not_called()
        with mock.patch.object(cli, "adb_binary", return_value="adb"), \
             mock.patch.object(subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()), \
             self.assertRaises(SystemExit):
            cli.main(["screenshot", "a.png", "b.png"])
        run.assert_not_called()

    def test_success_json_is_one_object(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "adb_binary", return_value="adb"), \
             mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, PNG, b"")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["screenshot", str(Path(tmp) / "截图.png")]), 0)
            self.assertEqual(json.loads(output.getvalue())["status"], "ok")

    def test_error_wrapper_prints_json_and_exits_1(self):
        with mock.patch.object(cli, 'main', side_effect=subprocess.TimeoutExpired('adb', 1)), \
                contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as code:
            cli.run([])
        self.assertEqual(code.exception.code, 1)
        self.assertIn('outcome of a write is unknown', json.loads(err.getvalue())['error'])

    def test_storage_policy_needs_no_device(self):
        with mock.patch.object(cli, 'adb_binary') as binary, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['storage', 'policy']), 0)
        binary.assert_not_called()
        self.assertIn('com.tencent.mm', json.loads(out.getvalue())['protected_packages'])

    def test_device_commands_require_explicit_target(self):
        for command in (['ui', '--package', 'x'], ['media-list'], ['storage', 'report', '--out', 'x'],
                        ['termux', 'id']):
            with self.subTest(command=command), mock.patch.dict(os.environ, bare_env(), clear=True), \
                    mock.patch.object(cli, 'adb_binary', return_value='adb'), \
                    mock.patch.object(subprocess, 'run') as run, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(command)
            run.assert_not_called()


class TermuxTests(unittest.TestCase):
    def test_termux_preserves_metacharacters_as_arguments_and_bounds_remote_process(self):
        values = ['python', '-c', 'print("$HOME; `id`")', "空格 ' 引号"]
        with mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(termux.termux_run(['adb', '-s', 'chosen'], values, 9), 0)
        call = run.call_args
        self.assertEqual(call.args[0][:5], ['adb', '-s', 'chosen', 'shell', '-T'])
        remote = shlex.split(call.args[0][5])
        self.assertEqual(remote[-len(values):], values)
        self.assertIn('--kill-after=2', remote)
        self.assertEqual(call.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(call.kwargs['timeout'], 14)

    def test_script_is_streamed_as_bytes_without_push_or_keyboard_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / '脚本 空格.sh'
            script.write_bytes(b'printf "%s\\n" "$1"\n')
            with mock.patch.object(cli, 'adb_binary', return_value='adb'), \
                 mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                self.assertEqual(cli.main(['--serial', 'chosen', '--timeout', '8', 'termux-script', str(script), 'a b']), 0)
            self.assertEqual(shlex.split(run.call_args.args[0][-1])[-4:], ['bash', '-s', '--', 'a b'])
            self.assertEqual(run.call_args.kwargs['input'], script.read_bytes())
            self.assertNotIn('stdin', run.call_args.kwargs)
            run.assert_called_once()

    def test_net_streams_the_standalone_probe_module(self):
        with mock.patch.object(cli, 'adb_binary', return_value='adb'), \
             mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(cli.main(['--serial', 'chosen', 'net', 'dns', 'example.test']), 0)
        self.assertEqual(shlex.split(run.call_args.args[0][-1])[-4:], ['python', '-', 'dns', 'example.test'])
        source = run.call_args.kwargs['input']
        self.assertTrue(source.startswith(b'#!/data/data/com.termux/files/usr/bin/python\n"""Small read-only'))
        self.assertNotIn(b'android_adb_kit', source)

    def test_net_source_is_lf_even_from_a_crlf_checkout(self):
        crlf = b'#!/data/data/com.termux/files/usr/bin/python\r\n"""Small read-only"""\r\n'
        with mock.patch.object(Path, 'read_bytes', return_value=crlf):
            self.assertEqual(termux.net_source(), crlf.replace(b'\r\n', b'\n'))

    def test_termux_requires_explicit_target_and_missing_command_never_executes(self):
        with mock.patch.dict(os.environ, bare_env(), clear=True), \
             mock.patch.object(cli, 'adb_binary', return_value='adb'), \
             mock.patch.object(subprocess, 'run') as run, \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['termux', 'id'])
        run.assert_not_called()
        with mock.patch.object(subprocess, 'run') as run, self.assertRaises(ValueError):
            termux.termux_run(['adb', '-s', 'chosen'], [], 8)
        run.assert_not_called()

    def test_remote_timeout_is_reported_once_without_retry(self):
        with mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 124)) as run, \
             contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(termux.termux_run(['adb', '-s', 'chosen'], ['sleep', '20'], 1), 124)
        run.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())['status'], 'timeout')


@unittest.skipIf(os.name == 'nt', 'the installer runs inside Termux (POSIX symlinks and modes)')
class NetInstallerTests(unittest.TestCase):
    def install(self, root, source):
        with mock.patch.object(Path, 'home', return_value=root), \
             mock.patch.dict(os.environ, {'PREFIX': str(root / 'usr')}), \
             mock.patch('sys.stdin', mock.Mock(buffer=io.BytesIO(source))), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            exec(termux.NET_INSTALLER, {})
        return json.loads(output.getvalue())

    def test_phone_tool_install_is_idempotent_atomic_and_hash_verified(self):
        source = termux.net_source()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'usr/bin').mkdir(parents=True)
            for _ in range(2):
                result = self.install(root, source)
                self.assertEqual(result['sha256'], hashlib.sha256(source).hexdigest())
            dest = root / '.local/bin' / termux.NET_COMMAND
            self.assertEqual(dest.read_bytes(), source)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / 'usr/bin' / termux.NET_COMMAND).resolve(), dest.resolve())
            self.assertEqual(list(dest.parent.iterdir()), [dest])

    def test_phone_tool_install_preserves_foreign_file_or_symlink(self):
        source = termux.net_source()
        for conflict in ('command', 'destination', 'destination-symlink'):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'usr/bin').mkdir(parents=True)
                dest = root / '.local/bin' / termux.NET_COMMAND
                dest.parent.mkdir(parents=True)
                outsider = root / 'foreign'
                outsider.write_bytes(b'keep')
                if conflict == 'command':
                    (root / 'usr/bin' / termux.NET_COMMAND).write_bytes(b'keep')
                elif conflict == 'destination':
                    dest.write_bytes(b'keep')
                else:
                    dest.symlink_to(outsider)
                with self.assertRaises(RuntimeError):
                    self.install(root, source)
                self.assertEqual(outsider.read_bytes(), b'keep')
                if dest.exists():
                    self.assertEqual(dest.read_bytes(), b'keep')


if __name__ == "__main__":
    unittest.main()
