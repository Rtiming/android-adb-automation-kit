"""Android ADB automation kit.

Library layer (standard library only unless noted):

* :mod:`~android_adb_kit.transport` - ``AdbTarget``, adb discovery, safe retries;
* :mod:`~android_adb_kit.registry` / :mod:`~android_adb_kit.resolver` - named devices bound to a
  verified hardware serial;
* :mod:`~android_adb_kit.wireless` - official TLS wireless ADB (pair, discover, connect);
* :mod:`~android_adb_kit.screen` - validated one-call screenshots (scaling needs Pillow);
* :mod:`~android_adb_kit.ui` / :mod:`~android_adb_kit.text` - fresh UI snapshots, exact taps and
  verified text entry (text entry needs ``uiautomator2``);
* :mod:`~android_adb_kit.media` / :mod:`~android_adb_kit.storage` - verified media copy, storage
  report and approval-gated cleanup;
* :mod:`~android_adb_kit.termux` / :mod:`~android_adb_kit.net` - Termux commands and read-only
  network probes run on the phone.

Application layer: :mod:`~android_adb_kit.cli` (``adbkit``) and
:mod:`~android_adb_kit.mcp_server` (``adbkit-mcp``, needs the ``mcp`` extra).
The v0.1 modules live in :mod:`android_adb_kit.classic`.
"""

__version__ = "0.2.0"

from .transport import AdbTarget, adb_binary  # noqa: E402

__all__ = ["AdbTarget", "adb_binary", "__version__"]
