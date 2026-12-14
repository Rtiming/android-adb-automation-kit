# MCP server

`adbkit-mcp` exposes the library to MCP clients over stdio.

```bash
pip install "android-adb-automation-kit[mcp,image]"   # image: screenshot scaling, contact sheets
adbkit-mcp                                            # or: python -m android_adb_kit.mcp_server
```

Client configuration (Claude Code, Claude Desktop, Cursor and others use the same shape):

```json
{
  "mcpServers": {
    "android-adb-kit": {
      "command": "adbkit-mcp",
      "env": { "ADB_BIN": "/path/to/platform-tools/adb" }
    }
  }
}
```

`ADB_BIN` is optional when `adb` is on `PATH`. `ADBKIT_DEVICES` and
`ADBKIT_STORAGE_POLICY` work as for the CLI.

## Tools

| Tool | Purpose |
|---|---|
| `phone_devices` | Devices grouped by hardware identity; registered ones appear as `profile:NAME`. Never connects. |
| `devices_status` | Registered profiles with `device` / `unverified` / `offline` / `unknown` state. Never connects. |
| `phone_wireless` | `discover`, `resolve` (read-only), `connect` (same phone only), `remember`. Pairing stays in the CLI. |
| `phone_screenshot` | Validated screenshot to a local path (`max_edge`, `jpeg` need Pillow). |
| `phone_ui` | Fresh UI snapshot of one package, input fields redacted. |
| `phone_ui_tap` | Tap the single enabled element matching exact selectors. |
| `phone_media_list` / `phone_media_pull` / `phone_media_preview` | See [media-files.md](media-files.md). |
| `phone_storage` | `report`, `junk_scan`, `junk_apply`, `clear_cache`, `uninstall`, `delete_plan`, `delete_apply`, `trash_purge`; see [storage-cleanup.md](storage-cleanup.md). |

Every device tool takes `serial`: an exact serial from `phone_devices` or
`profile:NAME`. A plain serial is pinned to its current transport id and
identity before the operation. Operations on one physical device run one at a
time (a long scan does not interleave with another write on the same phone);
other devices and tools stay responsive. A cancelled request is not replayed.

Free-form shell access and text entry are deliberately not exposed as tools.
