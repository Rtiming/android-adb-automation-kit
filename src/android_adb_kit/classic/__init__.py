"""The v0.1 automation modules, kept with their original behaviour.

These modules were top-level files in v0.1 (``tap_controller.py``,
``vision_controller.py``...). They now live here; only their import paths
changed. Import the module you need explicitly, because some of them require
optional dependencies:

* ``tap_controller``, ``device_controller``, ``tap_calibrator``,
  ``extended_verify``, ``config_loader``: standard library only;
* ``ime_controller``: ``uiautomator2`` (``pip install "android-adb-automation-kit[ui]"``);
* ``vision_controller``, ``app_scanner``: OpenCV, Tesseract, numpy and
  ``uiautomator2`` (``pip install "android-adb-automation-kit[vision]"``).

Script entry points moved from ``python tap_calibrator.py`` to
``python -m android_adb_kit.classic.tap_calibrator``.

Configuration is read from ``$ADBKIT_CLASSIC_CONFIG`` or ``./config.json``;
see :mod:`android_adb_kit.classic.config_loader`.
"""
