# Devices, screenshots, UI and Termux

## Choosing a target

Every device command needs an explicit target. `adbkit` never picks "the first
device" for you.

| How | Example | Notes |
|---|---|---|
| Exact serial | `adbkit --serial R5CT1234 shell id` | As printed by `adb devices -l` (USB serial, `IP:port` or an mDNS alias). |
| Registered name | `adbkit --device phone shell id` | Resolved to one transport after checking `ro.serialno`; see [wireless-adb.md](wireless-adb.md). |
| Profile serial | `adbkit --serial profile:phone ...` | Same as `--device`; this form is what the MCP tools accept. |
| Environment | `ANDROID_SERIAL=R5CT1234 adbkit shell id` | `ADB_SERIAL` or `ANDROID_SERIAL`, used only when no flag is given. |

`adb` itself is located through `$ADB_BIN`, then `PATH`, then the usual SDK
locations (`$ANDROID_HOME`, `~/Library/Android/sdk`, Homebrew, WinGet).
Commands `adbkit` does not know are passed to `adb` unchanged, with binary
stdout preserved, so `adbkit --device phone exec-out screencap -p > s.png` works.

In Python the same choice is an `AdbTarget`:

```python
from android_adb_kit import AdbTarget, adb_binary
from android_adb_kit.resolver import resolve

binary = adb_binary()
usb = AdbTarget("R5CT1234", binary=binary)
named = AdbTarget.from_profile(binary, resolve("profile:phone", binary=binary))  # pinned transport id
print(named.identity())  # cached ro.serialno
```

Only host queries that provably never reached an ADB server are retried. A
device command whose outcome is unknown (timeout, disconnect) is **never**
replayed; check the device before acting again.

## Screenshots

```bash
adbkit --device phone screenshot                     # $TMPDIR/android-screen-phone.png
adbkit --device phone screenshot shot.png
adbkit --device phone screenshot small.jpg --max-edge 1280 --format jpeg   # needs Pillow
```

One `adb exec-out screencap -p` call returns the PNG. The bytes are validated
(signature, chunk CRCs, IHDR/IDAT/IEND) before they atomically replace the
destination, so a failed or truncated capture never overwrites an older file.
Coordinates for taps must come from an unscaled screenshot.

A locked or dark screen gives a black screenshot. ADB cannot bypass a PIN,
pattern or fingerprint lock; unlock the phone (or keep it awake while charging
during development) before UI work.

## UI snapshot and exact taps

```bash
adbkit --device phone ui --package com.android.settings
adbkit --device phone ui-tap --package com.android.settings --text "Display"
adbkit --device phone ui-tap --package com.example.app --id com.example.app:id/save
```

- `ui` runs `uiautomator dump` into a private temporary file that is streamed
  back and removed in the same device call; output is accepted only when an end
  marker proves the dump completed. Nodes outside `--package` are dropped.
- Text of `EditText`/password fields is returned as `[private]`; labels such as
  `password: ...` or `token: ...` are redacted too.
- `ui-tap` takes a fresh snapshot and taps only when **exactly one enabled**
  node matches all given selectors (`--text`, `--desc`, `--id`, exact match).
  Switch rows are tapped near their right edge, where the switch is.
- Many apps (e.g. Flutter) put labels in `content-desc` instead of `text`.

## Verified text entry

`ui-type` (needs `pip install "android-adb-automation-kit[ui]"`) writes one
input field through accessibility and compares the read-back locally. The value
comes from **stdin**, never from argv, so it does not land in shell history or
process listings, and the receipt only says `verified`/`unverified`.

```bash
printf '%s' 'https://example.org/?a=1&b=2' |
  adbkit --device phone ui-type --package com.example.app --field 1 --expect-fields 2
printf '%s' "$VALUE" | adbkit --device phone ui-type --package com.example.app --id com.example.app:id/url
```

- Pick the field with `--id`, `--focused`, or `--field N --expect-fields M`
  (1-based; the total must match, or nothing is written).
- Nothing is written if the app is not in the foreground (multi-window aware);
  the write is a single RPC that is never retried.
- An empty stdin clears the field. Some apps return their placeholder as the
  value after clearing, which is reported as `unverified`.
- Submitting the form is a separate, explicit tap.

Why not `adb shell input text`? With a real IME active it reorders or drops
characters and cannot type most non-ASCII text. The classic
`IMEController` (ADB Keyboard broadcast) remains available for custom input
views without an accessibility node.

## Termux commands and network probes

These need [Termux](https://github.com/termux/termux-app) from its GitHub
release (a debuggable build, so `run-as com.termux` works).

```bash
adbkit --device phone termux -- python --version
adbkit --device phone termux -- bash -c 'printf "%s\n" "spaces and \"quotes\""'
adbkit --device phone termux-script ./check.sh "argument with spaces"
adbkit --device phone --timeout 15 net info
adbkit --device phone --timeout 15 net dns example.org
adbkit --device phone --timeout 15 net tcp example.org 443
adbkit --device phone --timeout 15 net http https://example.org/ --proxy http://127.0.0.1:7890
adbkit --device phone --timeout 15 net clash status      # local Clash/Mihomo controller, read-only
adbkit --device phone install-net                         # optional: adbkit-phone-net inside Termux
```

- `termux` keeps every argument as one argv element; only an explicit
  `bash -c` turns a string into code. A device-side `timeout` bounds the remote
  process even if the local ADB client exits; exit code 124 means it timed out
  and nothing was retried.
- `termux-script` streams a local script (or `-` for stdin) to `bash -s`; no
  file is left in shared storage.
- `net` streams the standalone `android_adb_kit/net.py` to Termux Python and
  prints one JSON object. HTTP probes report timings and status only, never
  bodies, query strings or proxy credentials. Without `--proxy` the default
  network is used, which may still be a VPN; do not call that a direct path.
  Only numeric loopback proxies and controllers are accepted.
- `install-net` installs the same file as `~/.local/bin/adbkit-phone-net`
  (0700) with a `$PREFIX/bin` link, atomically, refusing to overwrite files it
  does not own, and prints the SHA-256 read back. Re-run it after upgrading.

## Platform notes

- **Windows**: install Platform Tools with `winget install Google.PlatformTools`
  (found automatically) or set `ADB_BIN`. Run Python with UTF-8 output
  (`python -X utf8` or `$env:PYTHONUTF8=1`) when reading non-ASCII UI text.
- **macOS**: on a fresh ADB server `ADB_LIBUSB=0` is used by default, matching
  recent Platform Tools; an existing server is not touched.
- Temporary files default to the platform temp directory; pass explicit paths
  for anything you want to keep.
