#!/usr/bin/env python3
"""Find truncated images named in a Claude Image Tagger log, diagnose them, and recover what's possible.

Usage:
  python truncated_recovery.py LOG [LOG ...] --root PHOTO_DIR [--root DIR2] --out recovered [--dry-run]

LOG may be the tagger's console/GUI log, or failed_files.txt (one path per line).
Originals are NEVER modified. Output per file goes to --out/<name>/ plus recovery_map.csv (original -> recovered).
"""
import argparse, csv, io, re, struct, sys, zlib
from pathlib import Path
from PIL import Image, ImageFile

# Tagger lines: "FAILED IMG_1.jpg: image file is truncated (123 bytes not processed)"
FAIL_RE = re.compile(r"FAILED\s+(.+?):\s+(.*)$")
TRUNC_RE = re.compile(r"cannot identify image file|truncated|not enough image data|unexpected end of file|premature end|broken data stream", re.I)
IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp"}


def parse_logs(paths):
    """Return {name_or_path: reason} for failures that look like truncation."""
    return parse_text("\n".join(Path(lp).read_text(errors="replace") for lp in paths))


ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)[^\r\n]*$")


def parse_text(text, stats=None):
    """Return {file: reason}. Only 'FAILED <file>: <reason>' lines whose reason mentions truncation count.
    A bare-path-per-line list (failed_files.txt) is used only if the text has NO 'FAILED' lines at all,
    and only for lines that are purely an absolute path ending in an image extension."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    failed = [(l, FAIL_RE.search(l)) for l in lines]
    failed = [(l, m) for l, m in failed if m]
    found, trunc_lines = {}, 0
    for l, m in failed:
        if TRUNC_RE.search(m.group(2)):
            trunc_lines += 1
            reason = m.group(2).strip()
            # "cannot identify image file 'C:\\full\\path.jpg'" carries the full path: use it directly
            q = re.search(r"cannot identify image file '(.+)'", reason)
            key = q.group(1).replace("\\\\", "\\") if q else m.group(1).strip()
            found[key] = reason
    if not failed:
        for l in lines:
            if ABS_PATH_RE.match(l) and Path(l).suffix.lower() in IMG_EXT:
                found.setdefault(l, "listed in failed-files list (reason unknown; will be checked)")
    if stats is not None:
        stats.update(failed_lines=len(failed), truncation_lines=trunc_lines, unique_files=len(found))
    return found


def locate(name, roots):
    p = Path(name)
    try:
        if (p.is_absolute() or name.startswith("\\\\")) and p.exists():
            return [p]
    except OSError:
        pass
    base = p.name
    hits = []
    for r in roots:
        hits += [x.resolve() for x in Path(r).rglob(base) if x.is_file()]
    return hits


# ---------- diagnosis ----------
def jpeg_info(d):
    info = {"format": "JPEG", "has_soi": d[:2] == b"\xff\xd8"}
    info["has_eoi"] = d.rstrip(b"\x00")[-2:] == b"\xff\xd9"
    stripped = len(d) - len(d.rstrip(b"\x00"))
    info["trailing_zero_bytes"] = stripped
    info["progressive"] = False
    i, sof, sos = 2, None, None
    while i + 4 <= len(d):
        if d[i] != 0xFF:
            break
        mk = d[i + 1]
        if mk == 0xFF:
            i += 1; continue
        if mk in (0xD8, 0x01) or 0xD0 <= mk <= 0xD7:
            i += 2; continue
        L = struct.unpack(">H", d[i + 2:i + 4])[0]
        if mk in (0xC0, 0xC1, 0xC2):
            sof = mk; info["progressive"] = mk == 0xC2
            info["height"], info["width"] = struct.unpack(">HH", d[i + 5:i + 9])
        if mk == 0xDA:
            sos = i + 2 + L; break
        i += 2 + L
    info["header_ok"] = sof is not None and sos is not None
    info["scan_start"] = sos
    # embedded EXIF thumbnail (APP1) — small, but a guaranteed preview
    return info


def png_info(d):
    info = {"format": "PNG", "has_sig": d[:8] == b"\x89PNG\r\n\x1a\n"}
    i, idat, ok_chunks, bad = 8, 0, [], False
    info["has_iend"] = False
    while i + 8 <= len(d):
        n, t = struct.unpack(">I4s", d[i:i + 8])
        end = i + 12 + n
        if end > len(d):
            info["cut_in_chunk"] = t.decode("latin1"); break
        if t == b"IHDR":
            info["width"], info["height"] = struct.unpack(">II", d[i + 8:i + 16])
        if t == b"IDAT":
            idat += n
        if t == b"IEND":
            info["has_iend"] = True
        i = end
    info["idat_bytes"] = idat
    info["header_ok"] = "width" in info
    info["trailing_zero_bytes"] = len(d) - len(d.rstrip(b"\x00"))
    return info


def decode_partial(path):
    """Decode as much as possible. Returns (image, rows_ok_estimate, error)."""
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        im = Image.open(path); im.load()
        return im.convert("RGB"), None
    except Exception as e:
        return None, str(e)
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = False


def valid_rows(im, fmt):
    """Estimate how many rows contain real data. libjpeg/PIL pads the remainder with flat gray/black."""
    w, h = im.size
    px = im.load()
    step = max(1, w // 64)
    def flat(y):
        row = [px[x, y] for x in range(0, w, step)]
        return len(set(row)) <= 2
    # scan upward from bottom while rows are flat
    y = h - 1
    while y >= 0 and flat(y):
        y -= 1
    # a genuinely flat sky/black at the bottom is rare but possible; caller labels this an estimate
    return min(h, y + 1)


def exif_thumb(path):
    try:
        ex = Image.open(path).getexif()
        # thumbnail lives in IFD1; Pillow exposes via the raw APP1
    except Exception:
        return None
    return None


def raw_thumbnail(d):
    """Find an embedded JPEG thumbnail inside APP1/EXIF (a second SOI..EOI after the first marker)."""
    if d[:2] != b"\xff\xd8":
        return None
    i = d.find(b"Exif\x00\x00", 2, 70000)
    if i < 0:
        return None
    start = d.find(b"\xff\xd8\xff", i)
    if start < 0:
        return None
    end = d.find(b"\xff\xd9", start)
    if end < 0:
        return None
    blob = d[start:end + 2]
    try:
        Image.open(io.BytesIO(blob)).load()
        return blob
    except Exception:
        return None


def png_salvage(d):
    """Rebuild a PNG from complete chunks, truncating IDAT at last inflatable byte; return RGB image or None."""
    i = 8; ihdr = None; idat = b""; keep = []
    while i + 8 <= len(d):
        n, t = struct.unpack(">I4s", d[i:i + 8])
        body = d[i + 8:i + 8 + n]
        if t == b"IHDR": ihdr = body
        if t == b"IDAT": idat += body
        if t in (b"PLTE", b"tRNS"): keep.append((t, body))
        i += 12 + n
    if not ihdr:
        return None, 0
    w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", ihdr)
    if il:
        return None, 0
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ct]
    stride = (w * ch * bd + 7) // 8
    dec = zlib.decompressobj()
    try:
        raw = dec.decompress(idat)
    except zlib.error:
        raw = b""  # partial output lost on error; fall back to chunked feed
        dec = zlib.decompressobj(); raw = b""
        for k in range(0, len(idat), 1024):
            try: raw += dec.decompress(idat[k:k + 1024])
            except zlib.error: break
    rows = len(raw) // (stride + 1)
    if rows == 0:
        return None, 0
    def chunk(t, b): return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, rows, bd, ct, 0, 0, 0))
    for t, b in keep: out += chunk(t, b)
    out += chunk(b"IDAT", zlib.compress(raw[:rows * (stride + 1)])) + chunk(b"IEND", b"")
    return out, rows


# ---------- recovery ----------
def find_sibling(path, roots, size):
    """Another file with same stem/name that is larger or complete (backup, cloud copy, camera card)."""
    out = []
    for r in roots:
        for x in Path(r).rglob(path.stem + ".*"):
            if x.resolve() != path.resolve() and x.suffix.lower() in IMG_EXT:
                out.append(x)
    for x in Path(path).parent.glob(path.stem + "*"):
        if x.resolve() != path.resolve() and x not in out and x.suffix.lower() in IMG_EXT:
            out.append(x)
    return out


def recover(path, roots, outdir, dry=False):
    d = path.read_bytes()
    r = {"file": str(path), "size": len(d), "status": "", "recovered": "", "notes": []}
    fmt_info = jpeg_info(d) if d[:2] == b"\xff\xd8" else png_info(d) if d[:4] == b"\x89PNG" else {"format": "unknown"}
    r["format"] = fmt_info.get("format")
    if len(d) == 0:
        r["status"] = "EMPTY - nothing to recover"; return r
    if fmt_info["format"] == "unknown":
        r["status"] = "unrecognised format"; return r
    if not fmt_info.get("header_ok"):
        r["status"] = "HEADER DAMAGED - cut before pixel data; only a sibling copy can help"
        r["notes"].append(f"{len(d)} bytes, no usable header")
        return r

    complete = fmt_info.get("has_eoi") or fmt_info.get("has_iend")
    z = fmt_info.get("trailing_zero_bytes", 0)
    if z > 1024:
        r["notes"].append(f"{z} trailing zero bytes: file was padded (failed copy/disk sector loss); data after the last real byte is gone")
    # Is it actually truncated?
    im, err = decode_partial(path)
    try:
        Image.open(path).load(); strict_ok = True
    except Exception as e:
        strict_ok = False; r["notes"].append(f"strict decode: {e}")
    if complete and strict_ok:
        r["status"] = "NOT TRUNCATED - file is intact (the error may have been transient, e.g. file still being written; just retry tagging)"
        return r
    if im is None:
        r["status"] = "UNREADABLE even with tolerant decoding"; r["notes"].append(err or ""); return r

    w, h = im.size
    stem = path.stem
    dest = Path(outdir) / stem
    outs = []
    def save(name, data_or_img):
        if dry: outs.append(name + " (dry-run)"); return
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / name
        outs.append(str(p)); r.setdefault("outputs", []).append(p)
        if isinstance(data_or_img, bytes): p.write_bytes(data_or_img)
        else: data_or_img.save(p, **({"quality": 95, "subsampling": 0} if p.suffix == ".jpg" else {}))

    if fmt_info["format"] == "JPEG":
        rows = valid_rows(im, "JPEG")
        pct = 100 * rows / h
        r["pixels_recovered_pct"] = round(pct, 1)
        r["status"] = f"TRUNCATED - about {pct:.0f}% of the picture (top {rows} of {h} rows) is recoverable"
        if fmt_info["progressive"]:
            r["notes"].append("progressive JPEG: all rows are present but at lower detail, instead of a cut-off bottom")
        if rows >= 8:
            save(f"{stem}_partial_cropped.jpg", im.crop((0, 0, w, rows)))
        save(f"{stem}_partial_fullsize.jpg", im)  # gray bottom kept so dimensions match original
        # EXIF-preserved fixed copy: keep original bytes, strip zero padding, append EOI
        fixed = d.rstrip(b"\x00")
        if not fixed.endswith(b"\xff\xd9"): fixed += b"\xff\xd9"
        save(f"{stem}_eoi_repaired.jpg", fixed)
        th = raw_thumbnail(d)
        if th:
            t = Image.open(io.BytesIO(th))
            r["notes"].append(f"embedded EXIF thumbnail found ({t.size[0]}x{t.size[1]}) - full-frame preview of the lost area")
            save(f"{stem}_exif_thumbnail.jpg", th)
    else:
        blob, rows = png_salvage(d)
        if blob and rows:
            pct = 100 * rows / h
            r["pixels_recovered_pct"] = round(pct, 1)
            r["status"] = f"TRUNCATED - {rows} of {h} rows ({pct:.0f}%) recoverable"
            save(f"{stem}_partial_cropped.png", blob)
            save(f"{stem}_partial_fullsize.png", im)
        else:
            r["status"] = "TRUNCATED - no complete pixel rows recoverable (or interlaced PNG)"
    sib = find_sibling(path, roots, len(d))
    for s in sib:
        if s.stat().st_size > len(d):
            r["notes"].append(f"LARGER sibling found, probably the intact original: {s} ({s.stat().st_size} bytes) - use this instead")
    r["recovered"] = "; ".join(outs)
    return r


CSV_FIELDS = ["original_path", "original_size_bytes", "format", "status", "pixels_recovered_pct",
              "recovered_path", "recovered_type", "recommended", "notes", "log_reason"]
REC_ORDER = ["eoi_repaired", "partial_cropped", "partial_fullsize", "exif_thumbnail"]


def rec_type(p):
    st = Path(p).stem
    return next((t for t in REC_ORDER if st.endswith("_" + t)), "other")


def write_csv(results, path):
    """One row per (original, recovered file). Originals with nothing recovered still get a row."""
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # BOM so Excel reads UTF-8 paths
        w = csv.writer(f); w.writerow(CSV_FIELDS)
        for r in results:
            outs = r.get("outputs") or []
            pct = r.get("pixels_recovered_pct", "")
            best = None
            if outs:
                kinds = {rec_type(p): p for p in outs}
                best = (kinds.get("eoi_repaired") if isinstance(pct, (int, float)) and pct >= 99 else None) or kinds.get("partial_cropped") or outs[0]
            base = [r["file"], r.get("size", ""), r.get("format", ""), r["status"], pct]
            tail = [" | ".join(r["notes"]), r.get("reason", "")]
            if not outs:
                w.writerow(base + ["", "", "", *tail])
            for p in outs:
                w.writerow(base + [str(p), rec_type(p), "yes" if p == best else "", *tail])


def run(found, roots, out, dry=False, log=print, stop=lambda: False):
    results = []
    out = str(Path(out).resolve())
    for name, reason in sorted(found.items()):
        if stop(): log("Stopped."); break
        hits = locate(name, roots)
        if not hits:
            log(f"NOT FOUND: {name}")
            results.append({"file": name, "status": "NOT FOUND under search folders", "reason": reason, "notes": [], "outputs": []})
            continue
        for h in hits:
            log(f"TRUNCATED FILE FOUND: {h}")
            r = recover(h, roots, out, dry); r["reason"] = reason
            if len(hits) > 1: r["notes"].append(f"{len(hits)} files share this name")
            results.append(r)
            log(f"    {r['status']}")
            for n in r["notes"]: log(f"    · {n}")
            for p in r.get("outputs", []): log(f"    -> {p}")
    if not dry and results:
        csvp = Path(out) / "recovery_map.csv"
        write_csv(results, csvp)
        log(f"Original -> recovered map: {csvp}")
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="+")
    ap.add_argument("--root", action="append", default=[], help="folder(s) to search for the named files (and for intact copies)")
    ap.add_argument("--out", default="recovered")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    found = parse_logs(a.logs)
    print(f"{len(found)} unique truncated file(s) named in log")
    run(found, a.root, a.out, a.dry_run)

if __name__ == "__main__":
    main()
