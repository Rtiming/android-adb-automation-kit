# Changelog

All notable changes to this project are documented here. Dates are ISO 8601.

## [Unreleased]

### Fixed

- `adbkit net` and `install-net` now stream the Termux probe with LF line
  endings even from a Windows (CRLF) checkout; `.gitattributes` pins LF.

## [0.2.0] - 2026-12-13

v0.2 turns the flat v0.1 scripts into an installable package with a library
layer (`android_adb_kit.*`), an application layer (`adbkit` CLI and
`adbkit-mcp` MCP server) and the unchanged v0.1 modules in
`android_adb_kit.classic`.

### Added

- **Packaging**: `pyproject.toml` (Python >= 3.10), `src/` layout, console
  scripts `adbkit` and `adbkit-mcp`, `python -m android_adb_kit`. The library
  and CLI need only the standard library (plus `tzdata` on Windows); optional
  extras: `image` (Pillow), `ui` (uiautomator2), `vision` (OpenCV, Tesseract,
  numpy, uiautomator2, Pillow), `mcp`, `dev`.
- **`transport`**: `AdbTarget` (serial, pinned transport id, server), `adb`
  discovery (`ADB_BIN`, `PATH`, SDK locations, WinGet), retries only for host
  queries that provably never reached a server; device commands are never
  replayed.
- **`registry` / `resolver`**: private per-user device registry binding names
  to the hardware serial; resolution to one verified transport; a different
  phone at an old address is refused.
- **`wireless`**: TLS wireless ADB pairing (code via stdin only), mDNS discovery
  with a macOS Bonjour fallback, reconnect after port changes, `remember`,
  grouped device inventory.
- **`screen`**: one-call binary screenshots with full PNG validation and atomic
  replacement; optional scaling and JPEG.
- **`ui` / `text`**: fresh package-scoped UI snapshots with redaction, exact
  single-match taps (`ui.tap`), verified single-field text entry from stdin.
- **`media`**: time-window manifests, batched hash-verified pulls with receipts,
  built-in numbered contact sheets (Pillow), `PXL_` file-name timestamps.
- **`storage`**: report, junk scan/apply, cache clearing, uninstall,
  archived-media deletion and gallery-trash purge, all preview-first and
  plan-id checked; configurable protection policy (`storage-policy.json`,
  `adbkit storage policy`).
- **`termux` / `net`**: commands and scripts as the Termux user, standalone
  read-only network probes, optional `adbkit-phone-net` installer.
- **MCP server** tools: `phone_devices`, `devices_status`, `phone_wireless`,
  `phone_screenshot`, `phone_ui`, `phone_ui_tap`, `phone_media_list`,
  `phone_media_pull`, `phone_media_preview`, `phone_storage`; per-device
  serialisation of operations.
- Offline test suite (fake `adb`, no device), GitHub Actions matrix
  (Ubuntu/macOS/Windows × Python 3.10/3.12), docs for devices/UI, wireless ADB,
  media files, storage cleanup, MCP and troubleshooting, `SECURITY.md`,
  `CONTRIBUTING.md`, new examples `screenshot_and_ui.py` and `media_backup.py`.

### Changed (migration from v0.1)

- The top-level modules moved into a package. Update imports:

  | v0.1 | v0.2 |
  |---|---|
  | `from tap_controller import tap` | `from android_adb_kit.classic.tap_controller import tap` |
  | `from device_controller import DeviceController` | `from android_adb_kit.classic.device_controller import DeviceController` |
  | `from vision_controller import VisionController` | `from android_adb_kit.classic.vision_controller import VisionController` |
  | `from ime_controller import IMEController` | `from android_adb_kit.classic.ime_controller import IMEController` |
  | `from app_scanner import scan_app` | `from android_adb_kit.classic.app_scanner import scan_app` |
  | `from config_loader import CONFIG` | `from android_adb_kit.classic.config_loader import CONFIG` |
  | `python tap_calibrator.py --grid` | `python -m android_adb_kit.classic.tap_calibrator --grid` |
  | `python tap_controller.py --test` | `python -m android_adb_kit.classic.tap_controller --test` |
  | `python extended_verify.py` | `python -m android_adb_kit.classic.extended_verify` |
  | `python app_scanner.py` | `python -m android_adb_kit.classic.app_scanner` |

- `requirements.txt` was removed; install with `pip install -e ".[vision]"` for
  the v0.1 dependency set (`".[ui]"` for the IME controller only).
- The classic `config.json` is read from `$ADBKIT_CLASSIC_CONFIG`, else from
  the **current working directory** (v0.1 read it next to the module file,
  which was the repository root). Running from the repository root behaves as
  before.
- Classic modules no longer create `./screenshots` at import time; the folder
  is created when a screenshot or calibration file is first written.
- `extended_verify` and `app_scanner` now run from `main()`, so importing them
  has no side effects; `extended_verify.build_points(w, h)` returns the points.
- Behaviour of the classic modules is otherwise unchanged (they still build
  `adb` shell strings); new code should use the library layer.

## [0.1.0] - 2026-06

Initial public release: tap calibration and controller, device controller,
OpenCV/OCR vision controller, dual-strategy IME controller, app scanner,
extended precision verification, examples.

[0.2.0]: https://github.com/Rtiming/android-adb-automation-kit/compare/7ed0059...v0.2.0
[0.1.0]: https://github.com/Rtiming/android-adb-automation-kit/commit/7ed0059
