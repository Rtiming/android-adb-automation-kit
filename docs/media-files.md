# Media files

Photos, videos, recordings and other files are read from **shared storage**
(`/sdcard`) as files, not by scrolling through a gallery app. The phone is never
modified by these commands.

## Flow

1. **List** a time window into a manifest (metadata only).
2. **Review** the manifest and pick ids.
3. **Pull** the chosen ids, with SHA-256 verification and a receipt.
4. Optionally **preview** images as numbered contact sheets to choose by content.
5. Optionally free space with [storage-cleanup.md](storage-cleanup.md), using the receipts.

```bash
adbkit --device phone media-list --kind images --since 2026-09-29 --until 2026-09-30 \
    --out ./archive/photos-0929.json
adbkit --device phone media-pull --manifest ./archive/photos-0929.json \
    --ids 3f2a9c1b77d0,9b1e0aa4c3f2 --destination ./archive/originals
adbkit --device phone media-preview --manifest ./archive/photos-0929.json --ids all \
    --destination ./archive/preview          # needs Pillow
```

MCP equivalents: `phone_media_list`, `phone_media_pull`, `phone_media_preview`.

## Listing

| Option | Meaning |
|---|---|
| `--kind` | `images`, `videos`, `recordings` or `files` (`files` has no extension filter and needs `--directory`). |
| `--since` / `--until` | ISO dates or datetimes; `until` is **exclusive**. |
| `--tz` | IANA time zone. Defaults to the **phone's** `persist.sys.timezone`, not the computer's. |
| `--directory` | Shared-storage folder, repeatable. Must be under `/sdcard` or `/storage/emulated/0`. |
| `--recursive` | Include sub-folders and keep their layout (`relpath`) when pulling. Vendor private albums (`*/secretAlbum`) are pruned. |

Default folders (one level deep):

| Kind | Default | Vendor examples to pass with `--directory` |
|---|---|---|
| images | `/sdcard/DCIM/Camera` | `/sdcard/Pictures/Screenshots`, `/sdcard/DCIM/Screenshots`, `/sdcard/Pictures/WeiXin` (WeChat saved images) |
| videos | `/sdcard/DCIM/Camera` | `/sdcard/Movies` |
| recordings | `/sdcard/Recordings` | Xiaomi/HyperOS recorder: `/sdcard/Android/data/com.android.soundrecorder/files`, `/sdcard/MIUI/sound_recorder` |

A missing or unreadable folder is an error, not an empty result.

Capture time comes from the file name when it follows a known pattern
(`IMG_YYYYMMDD_HHMMSS`, `VID_...`, `PXL_...`, `Screenshot_YYYY-MM-DD-HH-MM-SS`,
or recorder names such as `2026年09月29日 15点32分`); those records are marked
`filename_local`. Everything else uses the file mtime and is marked
`mtime_not_capture_time`: a saved or imported file's mtime is not when it was
taken. Cloud-only gallery items are not on the device and are not listed.

The manifest records the phone's **hardware serial**, so a manifest made via
`profile:phone` can be used with the USB serial of the same phone and vice
versa. The MCP tool refuses to inline more than 200 records; give it a
`manifest_path` to save the full list and get a summary.

## Pulling

- The destination must have room for the files plus 1 GiB; otherwise nothing is
  copied. On macOS a destination under an unmounted `/Volumes/<name>` is refused.
- Device-side SHA-256 is read before the transfer and again after each batch
  (64 files per `adb pull`, unique names per batch); the local copy's size and
  hash must match. A changed source stops the run.
- Existing identical files are reused (`reused_verified`); a different file
  with the same name is kept and the new one gets a `__<hash>` suffix. Nothing
  is overwritten.
- Re-running the same manifest after an interruption reuses verified files.
- `media-receipt-<id>.json` is written next to the files only after success; it
  is the input for deleting the originals later.

## Contact sheets

`media-preview` pulls the selection (same checks) into `<destination>/originals`,
renders numbered sheets into `<destination>/sheets` (default 6 columns × 36
cells), and writes `preview-index-<id>.json` that maps every sheet cell number
to its manifest id. Sheets built from the same sources are reused. HEIC images
need `pillow-heif` installed; unreadable files show as an empty numbered cell.
