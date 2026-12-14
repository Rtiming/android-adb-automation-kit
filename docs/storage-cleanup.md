# Storage report and cleanup

Entry points: `adbkit --device phone storage <action>` or the MCP tool
`phone_storage`. Every destructive action is **preview first** and needs an
explicit approval flag; apply steps recompute the plan and refuse if anything
changed since the review.

## Order of work

1. **`report --out report.json`** (read-only): `df`, `dumpsys diskstats`
   categories and per-app apk/data/cache, big shared folders (`du`), files over
   `--large-mb` (default 200) sorted by *allocated* size (`sparse=true` marks
   unfinished downloads that free almost nothing), and third-party apps over
   300 MB not used for 30+ days (from App Standby history). The full JSON is
   saved; a summary is printed. Vendor private albums are excluded.
2. **`junk-scan --out scan.json`** (read-only): junk grouped by category, each
   with a `plan_id`.

   | Category | Approve as a whole? | What |
   |---|---|---|
   | `stale_installers` | yes | `.apk`/`.apks` inside an app folder older than that app's last update |
   | `thumbnails` | yes | `.thumbnails` folders |
   | `logs_temp` | yes | logs, temp files, dumps, partial downloads not modified in 24 h |
   | `app_external_cache` | yes | `Android/data/<pkg>/cache` (that level only) |
   | `installer_files` | review items | installers in Download etc. |
   | `online_video_cache` | review items | m3u8 segments, `.vdat`; names only in the saved scan |

   **`junk-apply --scan scan.json --category thumbnails --category logs_temp --approve`**
   rescans and deletes only categories whose `plan_id` is unchanged. Deletion
   runs in batches of 200 with a per-item `GONE`/`FAIL` report; items missing
   from truncated output are `unknown`, never "done".
3. Handle the rest by channel (each report item carries a `channel` hint):
   - **`clear-cache [--package P] [--exclude P] [--min-mb 50] [--approve]`**:
     `pm clear --cache-only` app by app (never `pm trim-caches`, which cannot
     exclude anything). App data, accounts and settings are untouched. Some ROMs
     (e.g. HyperOS on Android 16) never return from this command; each call is
     limited to 30 s, the run stops at the first timeout (`timeout_unknown`) and
     is not retried. Clear such caches in **Settings → Apps → app → Storage**.
   - **`uninstall --package P [--approve]`**: user-named third-party apps only;
     the preview shows size and last use. Uninstalling removes the app's data
     and cannot be undone. System apps are refused.
   - **archive-delete** (photos, videos, downloads): `media-list` → `media-pull`
     to an archive → `delete-plan --receipt R` → review → `delete-apply
     --receipt R --plan-id ID --approve`.
   - **in-app**: `Android/data/<pkg>` and gallery recycle bins. Clean them inside
     the app; deleting those files directly breaks the app's own records, so
     the tool refuses.
   - **review**: vendor system folders (e.g. `/sdcard/MIUI`); check what they
     are first.

## Deleting archived media

`delete-plan` reads `media-pull` receipts and rejects the **whole batch** if any
item fails a check: the local copy must exist with the same size and SHA-256,
must not live in a temporary directory, the receipt must belong to the current
phone (hardware serial), the phone file's hash must be unchanged, and the path
must be neither app-private nor protected. The `plan_id` binds the hardware
serial and the set of (path, hash).

`delete-apply` repeats all checks, requires the same `plan_id`, re-hashes each
file right before deleting it, confirms it is gone, and writes
`phone-delete-receipt-<plan_id>.json` next to the first receipt.

Some galleries move files deleted from the shell into their recycle bin (on
Xiaomi/HyperOS: `/sdcard/DCIM/.globalTrash`, name prefixed with dots); space is
freed only when the bin is emptied. Those files are reported as
`moved_to_gallery_trash` and not counted as freed. `trash-purge --receipt
<delete receipt>` previews, then with `--plan-id` and `--approve` removes only
recycle-bin copies whose hash equals the verified archive; the rest of the bin
is untouched.

## Protection policy

Never cleared, uninstalled or deleted by this tool (defaults):

- **Chat apps**: WeChat/QQ family (`com.tencent.mm`, `com.tencent.mobileqq`,
  QQ Mail, WeCom, TIM, ...), WhatsApp, Telegram, Signal, and their folders on
  shared storage (`Tencent`, `MicroMsg`, `WeiXin`, `QQ`, `WhatsApp`, `Telegram`, ...).
- **Payment / banking / brokerage / tax / wallet apps**, matched by a package
  regex (`alipay`, `bank`, `unionpay`, `wallet`, `paypal`, ...).
- **Personal media in junk scans**: camera, recordings, gallery recycle bin and
  vendor private albums.
- **Uninstall only**: `com.termux` and `com.termux.api`, which `adbkit termux`
  and `adbkit net` depend on.

Show the effective policy with `adbkit storage policy`. To change it, create
`<config dir>/storage-policy.json` (see [wireless-adb.md](wireless-adb.md#registry-file)
for the config directory) or set `ADBKIT_STORAGE_POLICY=/path/policy.json`.
Each field can be replaced (`field`) or extended (`extra_field`):

```json
{
  "extra_protected_packages": ["com.example.notes"],
  "extra_protected_package_regex": "\\.authenticator$",
  "extra_uninstall_guard": ["com.example.remotecontrol"],
  "extra_protected_dir_names": ["NotesVault"],
  "extra_protected_prefixes": ["/sdcard/Documents/Vault"]
}
```

Fields: `protected_packages`, `protected_package_regex`, `uninstall_guard`,
`protected_dir_names` (any path component), `protected_prefixes` (absolute
path prefixes), `private_albums` (`find -path` patterns). Unknown keys and
wrong types are rejected; a policy path set in the environment that does not
exist is an error rather than a silent fallback to defaults.
