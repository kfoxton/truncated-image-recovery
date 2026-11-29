# Truncated Image Recovery

Companion to [claude-image-tagger](https://github.com/kfoxton/claude-image-tagger). Reads its log, finds files that failed with
"image file is truncated", reports how much of each picture is recoverable, and writes recovered copies. **Originals are never modified.**

## Windows
Download `TruncatedImageRecovery-windows.zip` from Releases, extract it, run `TruncatedImageRecovery.exe`, choose the log (or paste lines), add the photo folder(s), and click *Find & recover*.

If Windows Defender flags it (e.g. Win32/Cloxer), that is a generic false positive for unsigned Python-built apps. Verify the zip against `SHA256SUMS.txt`, review the source here, or run from source (below). You can report it at https://www.microsoft.com/wdsi/filesubmission.

## Command line
    pip install -r requirements.txt
    python truncated_recovery.py tagger.log --root D:\Photos --out recovered [--dry-run]

## Outputs per file (`recovered/<name>/`)
- `_eoi_repaired.jpg` – original bytes plus the missing end marker (best choice when only a few bytes are missing, e.g. "48 bytes not processed")
- `_partial_cropped` / `_partial_fullsize` – decoded rows only / same size with the lost area grey
- `_exif_thumbnail.jpg` – small full-frame preview embedded by the camera
- `recovery_map.csv` (in the output folder; GUI also has *Export CSV…*): one row per original → recovered file, with the original's full path, status, % recovered, recovered file type and a `recommended` flag; notes flag a larger same-named file (probably the intact original).

Lost pixels can't be reconstructed; the real fix is an intact copy (backup, cloud, camera card).
