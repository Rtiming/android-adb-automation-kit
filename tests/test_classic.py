"""The v0.1 modules keep their behaviour under android_adb_kit.classic (offline checks only)."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest import mock

CLASSIC = ['config_loader', 'tap_controller', 'device_controller', 'tap_calibrator', 'extended_verify',
           'ime_controller', 'vision_controller', 'app_scanner']


def stub_heavy_modules():
    """Importable stand-ins for optional dependencies (OpenCV, Tesseract, numpy, uiautomator2)."""
    stubs = {}
    for name in ['cv2', 'numpy', 'pytesseract', 'uiautomator2']:
        try:
            stubs[name] = importlib.import_module(name)
        except ImportError:
            stubs[name] = ModuleType(name)
    if not hasattr(stubs['numpy'], 'ndarray'):
        stubs['numpy'].ndarray = type('ndarray', (), {})  # used in annotations at import time
    return stubs


class ClassicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        for name in CLASSIC:
            sys.modules.pop(f'android_adb_kit.classic.{name}', None)

    def fresh(self, name):
        """Import a classic module anew so it reads the config of the current working directory."""
        return importlib.import_module(f'android_adb_kit.classic.{name}')

    def test_all_modules_import_without_side_effects(self):
        with mock.patch.dict(sys.modules, stub_heavy_modules()), \
                mock.patch.object(subprocess, 'run') as run, mock.patch.object(subprocess, 'Popen') as popen:
            for name in CLASSIC:
                with self.subTest(module=name):
                    importlib.import_module(f'android_adb_kit.classic.{name}')
        run.assert_not_called()
        popen.assert_not_called()
        self.assertEqual(os.listdir(self.tmp.name), [])  # no ./screenshots created at import

    def test_config_file_from_environment_or_working_directory(self):
        Path('config.json').write_text(json.dumps({'device_serial': 'cwd-serial', 'screen_width': 1080}))
        config_loader = self.fresh('config_loader')
        self.assertEqual(config_loader.load_config()['device_serial'], 'cwd-serial')
        other = Path(self.tmp.name) / 'other.json'
        other.write_text(json.dumps({'device_serial': 'env-serial'}))
        with mock.patch.dict(os.environ, {'ADBKIT_CLASSIC_CONFIG': str(other)}):
            config = config_loader.load_config()
        self.assertEqual((config['device_serial'], config['screen_width']), ('env-serial', 1200))

    def test_tap_clamps_to_screen_and_uses_configured_serial(self):
        Path('config.json').write_text(json.dumps({'device_serial': 'fixture-serial'}))
        tap_controller = self.fresh('tap_controller')
        replies = [subprocess.CompletedProcess([], 0, 'Physical size: 1080x2400\n', ''),
                   subprocess.CompletedProcess([], 0, '', '')]
        with mock.patch.object(subprocess, 'run', side_effect=replies) as run:
            self.assertEqual(tap_controller.tap(5000, -3), (1079, 0))
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         ['adb -s fixture-serial shell wm size', 'adb -s fixture-serial shell input tap 1079 0'])

    def test_extended_verify_points_cover_screen(self):
        extended_verify = self.fresh('extended_verify')
        points = extended_verify.build_points(1000, 2000)
        self.assertEqual(len(points), 22)
        self.assertIn(('corner_br', 999, 1999), points)
        self.assertTrue(all(0 <= x < 1000 and 0 <= y < 2000 for _, x, y in points))

    def test_calibration_set_round_trip(self):
        CalibrationSet = self.fresh('tap_controller').CalibrationSet
        cs = CalibrationSet('demo')
        cs.add('ok', 10, 20, 'OK button')
        path = Path(self.tmp.name) / 'cal.json'
        with mock.patch('builtins.print'):
            cs.save(str(path))
        self.assertEqual(CalibrationSet.load(str(path)).get('ok'), (10, 20))


if __name__ == '__main__':
    unittest.main()
