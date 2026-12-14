# Contributing

Thanks for helping! Bug reports, docs fixes and focused pull requests are welcome.

## Setup

```bash
git clone https://github.com/Rtiming/android-adb-automation-kit.git
cd android-adb-automation-kit
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev,mcp]"
pytest
```

## Ground rules

- **Library vs. application.** New device capabilities go into a library module
  under `src/android_adb_kit/` with a plain Python API; `cli.py` and
  `mcp_server.py` only parse arguments, call the library and format results.
  The library must keep working with the standard library only; optional
  dependencies are imported lazily with an install hint.
- **Safety contracts are features.** Keep explicit targets, identity checks,
  no replay of device writes, preview-then-approve for anything destructive,
  and stdin for secrets. A change that weakens one needs a strong reason in
  the pull request.
- **ADB calls** go through `AdbTarget` with argv lists. Quote remote shell
  arguments with `shlex.quote`. Move binary data with `exec-out` or `pull`.
- **`net.py` is streamed to the phone** and must stay a single
  standard-library-only file (a test enforces this).
- **Classic modules** (`android_adb_kit.classic`) are kept for compatibility;
  fix bugs there, but put new features in the library layer.

## Tests

- Tests must run offline: stub `subprocess.run`, patch module functions, or use
  `tests/fixtures/fake_adb.py`. `tests/conftest.py` points `ADB_BIN` at a
  non-existent path and isolates the config directory, so an unstubbed call
  fails instead of reaching a real phone.
- Never commit real serials, IPs, account or file names from real devices, or
  screenshots of personal content. Use `192.0.2.x`, `example.org`, `phone1234`.
- CI runs on Ubuntu, macOS and Windows with Python 3.10 and 3.12; mark
  platform-specific tests with `skipIf` and a reason.

## Pull requests

- One topic per pull request; include tests for behaviour changes.
- Update the matching guide in `docs/` and add an entry to `CHANGELOG.md`.
- Hardware behaviour you verified on a real phone is welcome in the
  description (model, Android version), not in code comments.
