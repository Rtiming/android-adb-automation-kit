# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's
[security advisories](https://github.com/Rtiming/android-adb-automation-kit/security/advisories/new)
rather than a public issue. Include the affected version, a description and,
if possible, a reproduction that does not need a real device. You should get a
first answer within two weeks.

## Supported versions

Only the latest release receives fixes.

## What the kit protects against

- **Wrong-device actions.** Device commands need an explicit target. Registered
  names are bound to the phone's hardware serial (`ro.serialno`), checked before
  each use, and pinned to one ADB transport id for the operation.
- **Duplicate writes.** A device command whose outcome is unknown (timeout,
  disconnect, ambiguous error) is never retried automatically.
- **Secret exposure.** Wireless pairing codes and `ui-type` values are read from
  stdin, never from argv; receipts do not echo them; UI snapshots redact input
  and password fields; network probes never print response bodies, URL queries
  or proxy credentials. The device registry stores no pairing codes or keys and
  must be a private (`0600`) regular file.
- **Data loss.** Destructive storage operations require a preview, explicit
  approval and an unchanged plan id. Protected chat and payment apps and folders
  are never touched; archived media is deleted only after the local copy and
  the phone file are re-hashed.
- **Shell injection in the library layer.** ADB is invoked with argv lists, and
  remote shell arguments are quoted with `shlex.quote`.

## Out of scope / known limitations

- The classic v0.1 modules (`android_adb_kit.classic`) build `adb` command
  strings and run them through a local shell, as in v0.1. Do not pass untrusted
  input to them.
- `adbkit` passes unknown commands to `adb` unchanged; it is as powerful as
  `adb` itself. Anyone who can run it can control an authorized device.
- ADB authorization, pairing trust and keys are managed by Android Platform
  Tools, not by this kit.
- The kit does not root devices, bypass lock screens, or extract app data.

## Handling test data

Tests are offline and must not contain real device serials, IP addresses,
account names, file names from real phones or other personal data. Use the
documentation ranges `192.0.2.0/24`/`198.51.100.0/24`, `example.org` and
made-up serials such as `phone1234`.
