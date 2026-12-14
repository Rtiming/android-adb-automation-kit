# Troubleshooting

## Connection

| Symptom | What to do |
|---|---|
| `adb devices` shows `unauthorized` | Unlock the phone and accept "Allow USB debugging?" (tick "Always allow"). |
| `adb not found` | Install Android Platform Tools or set `ADB_BIN`. |
| Phone missing from `adb devices` over USB | Check the cable/port and the USB mode first; a phone that does not enumerate is not an ADB driver problem. |
| `The registered device is offline` | `--device` never falls back to another phone. Reconnect it, or use `wireless connect --endpoint IP:port`. |
| `ADB did not report a transport_id` | Update Platform Tools. |
| `daemon not running; starting now` repeatedly, or `ADB server didn't ACK` | The ADB server process is crashing. Read the server log (`$TMPDIR/adb.<uid>.log` on macOS/Linux) and check the `Version` line: with several `adb` copies installed, the first one that starts the server wins. Platform Tools 37.0.1 on macOS has been observed to crash in its mDNS code; `adbkit` prefers a newer copy (`>= 37.0.2`) when one is installed. |
| A write timed out | Its outcome is unknown. Check the phone before doing anything else; nothing is retried automatically. |
| `uiautomator2` connection fails (classic modules, `ui-type`) | `pip install -U uiautomator2` and run `python -m uiautomator2 init` once. |

## Screen and input

| Symptom | What to do |
|---|---|
| Black screenshot | The screen is off (`adbkit ... shell input keyevent KEYCODE_WAKEUP`) or locked; ADB cannot bypass a secure lock screen. |
| Taps land in the wrong place | Take coordinates from an unscaled screenshot; check curved edges, cutouts and gesture areas (`tap_safe()` in the classic module keeps a margin). |
| `adb shell input text` garbles characters | Use `ui-type` (accessibility `set_text`, verified) or the classic ADB Keyboard path. |
| `ui-tap` says it found 0 or several elements | Selectors are exact; check `ui --package` output. Labels are often in `content-desc` rather than `text`. |

## Shell pitfalls (when writing your own ADB scripts)

- **CRLF**: when adb allocates a PTY (interactive terminal, `-t`, some Windows
  setups) every `\n` becomes `\r\n`. Strip `\r` from text output and never move
  binary data through `adb shell cat`; use `adb pull` or `adb exec-out`.
- **stdin**: `adb` reads stdin. In a `while read` loop it swallows the rest of
  the list, so only the first item is processed and nothing fails. Use
  `adb ... </dev/null`, or `stdin=subprocess.DEVNULL` in Python (this kit does).
- **Two layers of quoting**: `adb shell` joins its arguments and the device
  shell parses them again. A path with spaces needs remote quoting
  (`adb shell "ls -l '/sdcard/My File.m4a'"`, `shlex.quote()` in Python); with
  only local quoting the command may silently act on a different file. `adb
  pull`/`push` do not use the remote shell, so do not add remote quotes there.
- **Empty or denied?** An empty `ls` does not tell "empty" from "permission
  denied"; check the exit code and stderr.
- **Hashing many files**: one `find ... -exec sha256sum {} +` is much faster
  than one `adb shell` per file.
- **Time zones**: file-name timestamps are the phone's wall clock, `mtime` is an
  absolute epoch. Read `getprop persist.sys.timezone` and compare in that zone.

## Termux

| Symptom | What to do |
|---|---|
| `run-as: package not debuggable` | Install Termux from its GitHub release; store builds are not debuggable. |
| `INSTALL_FAILED_SHARED_USER_INCOMPATIBLE` installing Termux:API | Termux and Termux:API must come from the same source (same signature). |
| `termux-*` command hangs | The Termux:API app is missing or lacks the permission. |
| Script on `/sdcard` fails with exit 126 | Shared storage is `noexec`; use `adbkit termux-script`, which streams the script to `bash -s`. |
| Clipboard writes are ignored on Android 16 | Android only allows clipboard writes from the foreground app; background writes via shell or Termux:API are denied. |
