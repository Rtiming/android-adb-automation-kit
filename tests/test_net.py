import ast
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest import mock

from android_adb_kit import net


class PhoneNetTests(unittest.TestCase):
    def test_http_never_returns_body_query_or_curl_error(self):
        secret_url = 'https://example.test/p?token=private'
        response = {'http_code': 200, 'time_total': 0.2, 'url_effective': secret_url,
                    'errormsg': secret_url, 'certs': 'private', 'remote_ip': '192.0.2.1'}
        process = subprocess.CompletedProcess([], 0, json.dumps(response).encode(), b'private')
        with mock.patch.object(net.subprocess, 'run', return_value=process) as run:
            result = net.probe_http(secret_url, None, 8)
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(result['host'], 'example.test')
        self.assertEqual(result['metrics']['http_code'], 200)
        self.assertIn('--disable', run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs['timeout'], 11)

    def test_only_explicit_numeric_loopback_proxy_and_controller_are_supported(self):
        for proxy in ['http://192.0.2.1:7890', 'http://user:secret@127.0.0.1:7890', 'ftp://127.0.0.1:7890']:
            with self.subTest(proxy=proxy), mock.patch.object(net.subprocess, 'run') as run, self.assertRaises(ValueError):
                net.probe_http('https://example.test/', proxy, 8)
            run.assert_not_called()
        for base in ['http://192.0.2.1:9090', 'http://secret@127.0.0.1:9090', 'http://127.0.0.1:9090?secret=yes']:
            with self.subTest(base=base), self.assertRaises(ValueError):
                net.controller_summary(base, 'status', 8)

    def test_controller_config_is_whitelisted_not_echoed(self):
        body = {'mode': 'rule', 'secret': 'private', 'authentication': ['private'], 'dns': {'secret': 'private'}}
        opener = mock.MagicMock()
        opener.open.return_value.__enter__.return_value = io.BytesIO(json.dumps(body).encode())
        with mock.patch.object(net.urllib.request, 'build_opener', return_value=opener):
            result = net.controller_summary('http://127.0.0.1:9090', 'status', 8)
        self.assertEqual(result['data']['mode'], 'rule')
        self.assertNotIn('private', json.dumps(result))

    def test_dns_hang_is_bounded_and_reports_no_raw_command(self):
        with mock.patch.object(net.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['private'], 1)) as run, \
             mock.patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(net.main(['--timeout', '1', 'dns', 'example.test']), 1)
        self.assertEqual(run.call_args.kwargs['timeout'], 1)
        self.assertNotIn('private', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['error_type'], 'TimeoutExpired')

    def test_tcp_probes_real_loopback_and_fails_after_listener_closes(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            address = listener.getsockname()
            with mock.patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(net.main(['tcp', address[0], str(address[1])]), 0)
            self.assertEqual(json.loads(output.getvalue())['status'], 'ok')
        with mock.patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(net.main(['--timeout', '1', 'tcp', address[0], str(address[1])]), 1)
        self.assertEqual(json.loads(output.getvalue())['status'], 'error')

    def test_module_is_standalone_for_termux(self):
        tree = ast.parse(Path(net.__file__).read_text(encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, 'relative imports would break `adbkit net`')
                imported.add((node.module or '').split('.')[0])
        stdlib = getattr(sys, 'stdlib_module_names', None)
        if stdlib:
            self.assertEqual(imported - set(stdlib), set())


if __name__ == '__main__':
    unittest.main()
