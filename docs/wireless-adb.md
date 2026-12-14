# Wireless ADB and the device registry

Android 11+ offers **Developer options → Wireless debugging** (TLS). The
pairing dialog shows a *pairing* port; the Wireless debugging page shows a
different *connect* port. Both change over time. The phone and the computer must
be able to reach each other; wireless debugging does not bypass the lock screen
and is not guaranteed to survive a network change or reboot.

## First pairing and registration

1. On the phone open **Pair device with pairing code**, then run (interactive
   prompt for the six digits):

   ```bash
   adbkit wireless pair --endpoint 192.0.2.20:37123
   ```

   Automation can pipe the code with `--code-stdin`. Never put the code in argv,
   files or docs; it is not stored anywhere.
2. Connect once with the port from the Wireless debugging page:
   `adbkit connect 192.0.2.20:40100` (plain `adb connect`).
3. Register the connected device under a name:

   ```bash
   adbkit wireless remember --name phone --serial 192.0.2.20:40100
   ```

   USB works the same way: `adbkit wireless remember --name phone --serial R5CT1234`.
   A name already bound to another hardware serial is never silently rebound.

Names must match `[a-z0-9-]{1,32}`. Profiles may carry `aliases` and any extra
fields you add with `registry.merge(...)`; unknown fields are preserved.

## Using a registered device

```bash
adbkit wireless devices                       # devices grouped by hardware identity
adbkit --device phone shell getprop ro.product.model
adbkit --device phone screenshot phone.png
adbkit wireless resolve --device phone        # read-only: which transport would be used
adbkit wireless discover                      # mDNS services seen by adb (plus Bonjour on macOS)
adbkit wireless connect --device phone --endpoint 192.0.2.20:40200
```

`--device` resolution:

1. Online transports are tried in order: USB serial, the phone's
   `adb-<serial>-*._adb-tls-connect._tcp` mDNS alias, its last endpoint. Each
   candidate's `ro.serialno` must equal the registered hardware serial, and the
   transport id is pinned for the operation.
2. If none is online, the phone's mDNS service and then its last endpoint are
   tried with `adb connect`. An endpoint that now belongs to a different phone
   is refused and no device command is run.
3. Otherwise the command fails with an actionable message. It never scans the
   network, guesses ports, restarts the shared ADB server or retries a device
   write.

`resolve` and `phone_devices`/`devices_status` (MCP) never connect anything.

## Registry file

| Platform | Default path |
|---|---|
| Linux / macOS | `$XDG_CONFIG_HOME/android-adb-kit/devices.json` (`~/.config/android-adb-kit/devices.json`) |
| Windows | `%APPDATA%\android-adb-kit\devices.json` |

Override with `ADBKIT_DEVICES=/path/devices.json` (or move the whole config
directory with `ADBKIT_CONFIG_DIR`). The file is written atomically under an
exclusive lock, must be a regular file owned by you with mode `0600` on POSIX,
and stores only names, hardware serials, model and connection hints. Pairing
codes and ADB keys stay with Platform Tools; revoke trust on the phone under
**Wireless debugging → Paired devices**. Keep the file out of version control
and do not copy it between machines.

## When connecting fails

Separate the layers: USB enumeration, ADB authorization, and wireless TLS.

- `unauthorized`: unlock the phone and accept the RSA prompt.
- No mDNS result: some networks block multicast. Pass the current `IP:port`
  with `wireless connect --endpoint`.
- The phone revoked pairing or was reset: pair again.
- `ADB did not report a transport_id`: update Platform Tools.

References: [Android ADB documentation](https://developer.android.com/tools/adb),
[Platform Tools release notes](https://developer.android.com/tools/releases/platform-tools).
