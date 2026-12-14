"""Offline test isolation: never read the developer's real registry, policy or adb."""
import pytest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv('ADBKIT_CONFIG_DIR', str(tmp_path / 'config'))
    for name in ('ADBKIT_DEVICES', 'ADBKIT_STORAGE_POLICY', 'ADB_SERIAL', 'ANDROID_SERIAL', 'ADB_SERVER_SOCKET'):
        monkeypatch.delenv(name, raising=False)
    # Any test that forgets to stub adb fails loudly instead of touching a real device.
    monkeypatch.setenv('ADB_BIN', str(tmp_path / 'no-real-adb-in-tests'))
    yield
