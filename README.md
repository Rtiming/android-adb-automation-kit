<h1 align="center">Android ADB Automation Kit</h1>

<p align="center">
  <strong>Drive Android phones from Python over plain ADB — no root, no Appium, no app instrumentation.</strong>
</p>

<p align="center">
  Identity-checked targets · validated one-call screenshots · exact UI taps · verified media copy ·
  approval-gated storage cleanup · official wireless ADB · MCP server
</p>

<p align="center">
  For developers and testers who script their own Android phones, and for AI agents that need a safe way to operate one.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.2.0-orange.svg" alt="Version 0.2.0">
  <img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT License">
  <img src="https://img.shields.io/badge/python-3.10%2B-blue.svg" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/root-not%20required-brightgreen.svg" alt="No root required">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg" alt="Platform">
</p>

<p align="center">
  <a href="./README.zh-CN.md">简体中文</a> · <a href="#features">Features</a> · <a href="#installation">Installation</a> ·
  <a href="#quick-start">Quick Start</a> · <a href="#modules">Modules</a> · <a href="#safety-boundaries">Safety</a> ·
  <a href="./CHANGELOG.md">Changelog</a>
</p>

---

## Why this kit?

Phone automation usually fails in quiet ways: a command goes to the wrong phone
because a wireless IP was reused, a timed-out tap is retried and fires twice,
`adb shell input text` mangles characters, a "copied" photo is truncated, a
cleanup script deletes something nobody reviewed. This kit is built around
those failure modes:

- every device command has an **explicit target**, and a registered name is
  bound to the phone's **hardware serial**, checked before each use;
- device commands whose outcome is unknown are **never replayed**;
- binary data never passes through a text shell, and every copy is
  **hash-verified** on both ends;
- anything destructive is **preview → review → approve**, with protected apps
  and folders that are never touched.

v0.2 turns the v0.1 scripts into a standard Python package with a library
layer, a CLI (`adbkit`) and an MCP server (`adbkit-mcp`). The original v0.1
modules are kept unchanged in `android_adb_kit.classic`.

## Features

**Library (standard library only unless noted)**

- **Targets** — `AdbTarget` wraps serial, pinned transport id and server; safe
  retries only for host queries that provably never reached a server.
- **Device registry** — friendly names bound to `ro.serialno`, stored in a
  private per-user config file; USB, mDNS and IP aliases of one phone are grouped.
- **Wireless ADB** — pair (code via stdin only), discover (ADB mDNS + macOS
  Bonjour fallback), reconnect the *same* phone after its port changes.
- **Screenshots** — one `exec-out screencap` call, PNG fully validated before
  it atomically replaces the destination; optional scaling/JPEG (Pillow).
- **UI** — fresh, package-scoped `uiautomator` snapshots with input fields
  redacted; taps only when exactly one enabled element matches.
- **Text entry** — `ui-type` writes one field from stdin and verifies the
  read-back without echoing it (uiautomator2).
- **Media** — time-window manifests, batched pulls with device/local SHA-256
  checks and receipts, numbered contact sheets (Pillow).
- **Storage** — report, junk scan, cache clearing, uninstall, deletion of
  archived media and gallery-trash purge, all preview-first with a
  configurable protection policy.
- **Termux & network probes** — run commands as the Termux user via `run-as`,
  stream scripts, and read-only DNS/TCP/HTTP/Clash probes from the phone.

**Applications**

- **`adbkit` CLI** — all of the above plus pass-through to `adb`.
- **`adbkit-mcp`** — MCP tools for devices, wireless, screenshot, UI, media
  and storage (optional `mcp` extra).
- **Classic v0.1 modules** — tap calibration, `DeviceController`, OpenCV/OCR
  `VisionController`, dual-strategy `IMEController`, app scanner.

## Installation

### 1. Platform Tools

```bash
brew install android-platform-tools          # macOS
sudo apt-get install adb                      # Debian/Ubuntu
winget install Google.PlatformTools           # Windows
```

Or point `ADB_BIN` at any `adb` binary. Enable **Developer options → USB
debugging** on the phone, connect it and accept the authorization prompt:

```bash
adb devices -l
```

### 2. The package

The kit is not on PyPI yet; install from a clone (or with
`pip install "git+https://github.com/Rtiming/android-adb-automation-kit"`):

```bash
git clone https://github.com/Rtiming/android-adb-automation-kit.git
cd android-adb-automation-kit
pip install -e .                 # library + adbkit CLI (no third-party dependencies)
pip install -e ".[image]"        # + screenshot scaling/JPEG and contact sheets (Pillow)
pip install -e ".[ui]"           # + ui-type and the classic IME controller (uiautomator2)
pip install -e ".[mcp]"          # + adbkit-mcp server
pip install -e ".[vision]"       # + classic OpenCV/Tesseract vision modules
```

Python 3.10+ on macOS, Linux or Windows. The classic vision modules also need
the Tesseract binary (`brew install tesseract`, `apt-get install tesseract-ocr`).

## Quick Start

```bash
adbkit --help
adbkit wireless devices                                    # who is connected, grouped by hardware
adbkit wireless remember --name phone --serial R5CT1234    # bind a name to this phone

adbkit --device phone screenshot shot.png
adbkit --device phone ui --package com.android.settings
adbkit --device phone ui-tap --package com.android.settings --text "Display"
printf '%s' 'hello, world' | adbkit --device phone ui-type --package com.example.app --focused

adbkit --device phone media-list --kind images --since 2026-09-29 --until 2026-09-30 --out photos.json
adbkit --device phone media-pull --manifest photos.json --ids all --destination ./originals

adbkit --device phone storage report --out report.json
adbkit --device phone storage junk-scan --out junk.json
adbkit --device phone shell getprop ro.product.model       # anything else goes to adb
```

From Python:

```python
from android_adb_kit import AdbTarget, adb_binary, screen, ui
from android_adb_kit.resolver import resolve

binary = adb_binary()
phone = AdbTarget.from_profile(binary, resolve("profile:phone", binary=binary))
print(phone.identity())                                       # verified hardware serial
screen.screenshot(phone, "shot.png")
nodes = ui.snapshot(phone, "com.android.settings")
ui.tap(phone, "com.android.settings", text="Display")
```

MCP: run `adbkit-mcp` and register it in your client — see [docs/mcp-server.md](docs/mcp-server.md).

More examples live in [`examples/`](examples/).

## Modules

| Module | Layer | Purpose | Extra deps |
|---|---|---|---|
| `android_adb_kit.transport` | library | `AdbTarget`, `adb` discovery, environment, safe retries | — |
| `android_adb_kit.registry` | library | Private device registry (names ↔ hardware serial) | — |
| `android_adb_kit.resolver` | library | Name → one verified, pinned transport | — |
| `android_adb_kit.wireless` | library | Pair, discover, connect, remember, inventory | — |
| `android_adb_kit.screen` | library | Validated screenshots | Pillow for scaling/JPEG |
| `android_adb_kit.ui` | library | UI snapshot, exact select and tap | — |
| `android_adb_kit.text` | library | Verified single-field text entry | `uiautomator2` |
| `android_adb_kit.media` | library | Inventory, verified pull, contact sheets | Pillow for sheets |
| `android_adb_kit.storage` | library | Report, junk scan, cache/uninstall, archived-media deletion, policy | — |
| `android_adb_kit.termux` | library | `run-as com.termux` commands and scripts | Termux on the phone |
| `android_adb_kit.net` | library | Standalone read-only network probes (runs on the phone) | — |
| `android_adb_kit.cli` | application | `adbkit` command | — |
| `android_adb_kit.mcp_server` | application | `adbkit-mcp` MCP server | `mcp` |
| `android_adb_kit.classic.*` | v0.1 | `tap_controller`, `device_controller`, `vision_controller`, `ime_controller`, `app_scanner`, `tap_calibrator`, `extended_verify`, `config_loader` | `vision` / `ui` |

Guides: [devices & UI](docs/device-and-ui.md) · [wireless ADB](docs/wireless-adb.md) ·
[media files](docs/media-files.md) · [storage cleanup](docs/storage-cleanup.md) ·
[MCP server](docs/mcp-server.md) · [troubleshooting](docs/troubleshooting.md)

## Configuration

| Variable | Meaning |
|---|---|
| `ADB_BIN` | `adb` executable to use |
| `ADB_SERIAL` / `ANDROID_SERIAL` | Default serial when no `--serial`/`--device` is given |
| `ADBKIT_CONFIG_DIR` | Config directory (default `~/.config/android-adb-kit`, `%APPDATA%\android-adb-kit` on Windows; honours `XDG_CONFIG_HOME`) |
| `ADBKIT_DEVICES` | Device registry file (default `<config dir>/devices.json`) |
| `ADBKIT_STORAGE_POLICY` | Storage protection policy file (default `<config dir>/storage-policy.json`, optional) |
| `ADBKIT_CLASSIC_CONFIG` | Config file of the classic modules (default `./config.json`, see `config.example.json`) |

## Safety boundaries

- **No implicit target.** Without `--serial`, `--device` or `ADB_SERIAL`,
  device commands refuse to run (or go to plain `adb`, which errors on multiple
  devices). A registered name never falls back to another phone.
- **No replays.** Only host queries that failed before reaching an ADB server
  are retried. Timed-out or interrupted device commands are reported as
  unknown; check the device yourself.
- **No secrets in argv or logs.** Pairing codes and `ui-type` values come from
  stdin; receipts never echo them; UI snapshots redact input fields.
- **Read-only by default.** `report`, `junk-scan`, `media-list`, `ui`, `net`
  and the `wireless` queries never change the phone. Everything destructive
  needs `--approve` (MCP: `approved=true`) after a preview, and is re-planned
  and compared with the reviewed plan before it runs.
- **Protected data.** Chat apps (WeChat/QQ family, WhatsApp, Telegram, Signal)
  and payment/banking apps are never cleared, uninstalled or deleted; app-private
  folders must be cleaned inside the app; local archives in temp directories are
  not accepted as backups. The policy is configurable
  ([storage-cleanup.md](docs/storage-cleanup.md#protection-policy)).
- **Not covered.** No root, no lock-screen bypass, no keystore or app-database
  extraction. The classic v0.1 modules build `adb` shell strings and keep their
  original behaviour; prefer the v0.2 library for untrusted input.

See also [SECURITY.md](SECURITY.md).

## Project structure

```
android-adb-automation-kit/
├── src/android_adb_kit/
│   ├── transport.py registry.py resolver.py wireless.py     # targets and devices
│   ├── screen.py ui.py text.py                              # screen and UI
│   ├── media.py storage.py                                  # files and storage
│   ├── termux.py net.py                                     # Termux and network probes
│   ├── cli.py mcp_server.py                                 # applications
│   └── classic/                                             # v0.1 modules
├── tests/            # offline tests (fake adb, no device needed)
├── docs/             # guides
├── examples/
├── config.example.json   # classic modules
└── pyproject.toml
```

## Development

```bash
pip install -e ".[dev,mcp]"
pytest
```

Tests are fully offline: `adb` is replaced by stubs or a fake script, and the
suite refuses to run a real `adb`. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Version 0.2.0 (December 2026), which split the code into a library layer and the `adbkit` CLI and MCP server. CI runs the offline test suite on Linux, macOS and Windows with Python 3.10 and 3.12. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

MIT
