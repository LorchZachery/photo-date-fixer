#!/usr/bin/env python3
"""Fix the date taken of photos and videos: write it into the file, shift it, or set it.

Without --apply this only shows the plan. With --apply every byte it changes is recorded in an undo
journal (undo.py puts it back). Photo pixels are never re-encoded.

Modes (pick one; default is --from auto):
  --from auto       Files with no date taken inside them get one from their Google Takeout JSON, or from
                    the file name (IMG_20210305_123456.jpg, WhatsApp IMG-20210305-WA0001.jpg, ...).
                    Files that already have one are left alone.
  --from takeout | filename | mtime
                    Use only that source. mtime (the file's modified time) is usually the copy date: use it
                    only when you know it is right.
  --shift +2h       Move existing dates taken by a fixed amount (camera clock wrong, time zone not changed
                    on a trip). Units: y (365 days), d, h, m, s, e.g. -1d3h, +45m, +1y.
  --set "1998-07-04 12:00"
                    Give every file the same date (scans of old prints, a folder from one event).

What gets written:
  JPEG, HEIC, TIFF/RAW, WebP, PNG with EXIF: the existing date fields are overwritten in place.
  JPEG and PNG with no EXIF: a small new EXIF block (date taken, time zone, and GPS from Takeout).
  MP4/MOV: the movie header creation time (UTC) and Apple's creation date.
  Every changed file also gets its modified time set to the date taken (--no-file-times to skip).
  Files that can't hold a date (no EXIF date field to overwrite, GIF, AVI...) get the file time only.

Examples:
  python3 scripts/fix_dates.py ~/Downloads/Takeout                      # preview
  python3 scripts/fix_dates.py ~/Downloads/Takeout --apply
  python3 scripts/fix_dates.py ~/Pictures/WhatsApp --from filename --apply
  python3 scripts/fix_dates.py ~/Pictures/Italy --shift +9h --apply     # camera still on home time
  python3 scripts/fix_dates.py scans/ --set "1987-12-25 10:00" --apply
  python3 scripts/fix_dates.py ~/Pictures --file-times-only --apply     # only sort order in Finder/Explorer
  python3 scripts/fix_dates.py ~/Downloads/Takeout --file-times --apply # write dates, and fix every file time
"""
import argparse
import datetime as _dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photokit as pk  # noqa: E402


def parse_shift(s):
    m = re.fullmatch(r"\s*([+-])?((?:\d+(?:\.\d+)?[ydhms]\s*)+)", s or "")
    if not m:
        raise pk.Fail(f"Can't read the shift {s!r}. Examples: +2h, -1d3h, +45m, +1y, -30s.")
    total = 0.0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)([ydhms])", m.group(2)):
        total += float(num) * {"y": 365 * 86400, "d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return _dt.timedelta(seconds=-total if m.group(1) == "-" else total)


def parse_set(s):
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
                "%Y:%m:%d %H:%M:%S", "%Y-%m", "%Y"):
        try:
            return _dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise pk.Fail(f"Can't read the date {s!r}. Use YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD HH:MM:SS'.")


def embedded_date(cands):
    return next((c for c in cands if c["source"] in ("exif", "quicktime-apple", "quicktime")), None)


def plan_file(path, meta, cands, tk, a, zone, delta, fixed):
    """-> dict describing what to do with one file (action None = nothing)."""
    p = {"path": path, "action": None, "reason": "", "old": None, "new": None, "offset": None, "source": None,
         "gps": None, "note": None}
    inside = embedded_date(cands)
    p["old"] = inside["local"] if inside else None
    if a.set:
        p.update(action="write", new=fixed, source="set", offset=None)
    elif a.shift:
        if not inside:
            p["reason"] = "no date taken inside the file to shift"
            return p
        p.update(action="write", new=inside["local"] + delta, source="shift", offset=inside.get("offset"),
                 delta=delta)
    elif a.file_times_only:
        b = pk.best(cands)
        if not b:
            p["reason"] = "no date found"
            return p
        p.update(action="times", new=b["local"], source=b["source"], offset=b.get("offset"))
    else:
        if inside and not a.overwrite:
            p["reason"] = "date taken already inside the file"
            if a.file_times:
                p.update(action="times", new=inside["local"], source=inside["source"], offset=inside.get("offset"))
            return p
        want = {"auto": ("takeout", "filename"), "takeout": ("takeout",), "filename": ("filename",),
                "mtime": ("mtime",)}[a.source]
        pool = [c for c in cands if c["source"] in want]
        b = pk.best(pool) if a.source == "auto" else (pool[0] if pool else None)
        if not b:
            p["reason"] = {"auto": "no Takeout JSON and no date in the file name",
                           "takeout": "no matching Takeout JSON", "filename": "no date in the file name",
                           "mtime": "no modified time"}[a.source]
            return p
        if inside and abs((inside["local"] - b["local"]).total_seconds()) < 1:
            p["reason"] = "date inside already matches"
            return p
        p.update(action="write", new=b["local"], source=b["source"], offset=b.get("offset"), note=b.get("note"))
        if b["source"] == "takeout" and tk and not a.no_gps:
            p["gps"] = pk.takeout_times(tk[1])[1]
    if p["new"] is not None and not pk.plausible(p["new"]):
        p.update(action=None, reason=f"new date {p['new']} is not plausible")
    return p


def apply_plan(p, meta, zone, journal, set_file_times):
    done = []
    local, off = p["new"], p["offset"]
    if off is None and p.get("delta") is None:
        off = zone.offset_at(local)  # new EXIF gets the zone it was converted with
    utc = zone.to_utc(local, off)
    if p["action"] == "write":
        fmt = meta.get("format")
        locs = meta.get("exif_locs") or {}
        if fmt == "quicktime" and meta.get("mvhd_loc"):
            done += pk.write_quicktime_dates(meta, utc, journal)
        elif ("DateTimeOriginal" in locs or "DateTimeDigitized" in locs) and p.get("delta") is not None:
            ch = []  # --shift: move each date field by the same amount from its own value
            for name in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                old = pk.parse_exif_date(meta.get("exif_" + name))
                if old is not None:
                    ch += pk.write_exif_dates(meta, old + p["delta"], None, journal, fields=(name,))
            if ch and meta.get("png_exif_chunk"):
                pk.fix_png_crc(meta, journal)
            done += ["EXIF " + ", ".join(ch)] if ch else []
        elif "DateTimeOriginal" in locs or "DateTimeDigitized" in locs:
            ch = pk.write_exif_dates(meta, local, off, journal)
            if ch and meta.get("png_exif_chunk"):
                pk.fix_png_crc(meta, journal)
            done += ["EXIF " + ", ".join(ch)] if ch else []
        elif fmt == "jpeg" and meta.get("jpeg_ok") and not meta.get("has_exif"):
            if pk.insert_jpeg_exif(meta, local, off, p["gps"], journal):
                done.append("new EXIF block" + (" with GPS" if p["gps"] else ""))
        elif fmt == "png" and not meta.get("has_exif"):
            if pk.insert_png_exif(meta, local, off, p["gps"], journal):
                done.append("new PNG EXIF chunk" + (" with GPS" if p["gps"] else ""))
    if set_file_times or p["action"] == "times":
        if pk.set_times(meta["path"], utc.timestamp(), journal):
            done.append("file time")
    return done


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("paths", nargs="+", help="photo/video files or folders (searched recursively)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--from", dest="source", choices=["auto", "takeout", "filename", "mtime"], default="auto")
    g.add_argument("--shift", help="move existing dates taken, e.g. +2h, -1d, +1y")
    g.add_argument("--set", help='give every file this date, e.g. "1998-07-04 12:00"')
    g.add_argument("--file-times-only", action="store_true",
                   help="only set file modified times to the date taken; never touch file contents")
    ap.add_argument("--overwrite", action="store_true",
                    help="with --from: replace a date taken already inside the file (default: keep it)")
    ap.add_argument("--file-times", action="store_true",
                    help="also set the modified time of files that already have the right date taken")
    ap.add_argument("--no-file-times", action="store_true", help="never change file modified times")
    ap.add_argument("--no-gps", action="store_true", help="don't copy Takeout GPS into new EXIF blocks")
    ap.add_argument("--tz", help="time zone for UTC times and new EXIF: Area/City or +HH:MM (default: this computer's)")
    ap.add_argument("--apply", action="store_true", help="make the changes (default: preview only)")
    ap.add_argument("--journal", help="undo journal path (default: .photo-date-fixer/ in the first folder)")
    ap.add_argument("--limit", type=int, default=30, help="rows to list in the report (default 30)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    if a.file_times and a.no_file_times:
        raise pk.Fail("--file-times and --no-file-times contradict each other.")
    zone = pk.Zone(a.tz)
    delta = parse_shift(a.shift) if a.shift else None
    fixed = parse_set(a.set) if a.set else None
    takeout = pk.TakeoutIndex()
    plans = []
    for path in pk.walk_media(a.paths):
        meta = pk.read_meta(path)
        tk = takeout.find(path)
        tk = (tk[0], tk[1]) if tk[0] else None
        cands = pk.candidates(meta, zone, tk, use_mtime=(a.source == "mtime"))
        p = plan_file(path, meta, cands, tk, a, zone, delta, fixed)
        p["write_as"] = pk.how_written(meta) if p["action"] == "write" else ("file time" if p["action"] else "")
        if p["action"] == "write" and p["gps"] and p["write_as"].startswith("new"):
            p["write_as"] += " with GPS"
        if p["action"] == "write" and not a.no_file_times and not p["write_as"].startswith("file time"):
            p["write_as"] += ", file time"
        if p["action"] == "write" and a.no_file_times and p["write_as"].startswith("file time only"):
            p.update(action=None, reason="can only get a file time, and --no-file-times is set")
        if p["action"] == "times":
            target = zone.to_utc(p["new"], p["offset"]).timestamp()
            if abs((meta.get("mtime") or 0) - target) < 1:
                p.update(action=None, reason="file time already right")
        if meta["errors"]:
            p["note"] = "; ".join(meta["errors"])
            if p["action"] == "write":
                p.update(action=None, reason="file could not be read fully; not changed")
        plans.append((p, meta))

    todo = [(p, m) for p, m in plans if p["action"]]
    journal = None
    if a.apply and todo:
        first = os.path.expanduser(a.paths[0])
        folder = first if os.path.isdir(first) else os.path.dirname(os.path.abspath(first))
        journal = pk.Journal(a.journal or pk.default_journal_path(folder, "fix_dates"), "fix_dates.py", argv)
        for p, meta in todo:
            try:
                p["done"] = apply_plan(p, meta, zone, journal, not a.no_file_times)
            except Exception as ex:  # one bad file must not stop the run or lose the undo journal
                p["done"] = []
                p["error"] = str(ex) if isinstance(ex, (OSError, pk.Fail)) else f"{type(ex).__name__}: {ex}"
        journal.close()

    if a.json:
        pk.out_json({"applied": bool(a.apply), "time_zone": zone.label, "journal": journal.path if journal else None,
                     "files": len(plans), "changes": len(todo),
                     "plans": [p for p, _ in plans]})
        return 0
    print(report(plans, todo, a, zone, journal))
    return 0


def report(plans, todo, a, zone, journal):
    out = []
    verb = "Changed" if a.apply else "Would change"
    writes = [p for p, _ in todo if p["action"] == "write"]
    times = [p for p, _ in todo if p["action"] == "times"]
    out.append("## Photo dates: " + ("done" if a.apply else "preview (nothing changed yet)") + "\n")
    out.append(f"{len(plans)} files checked. {verb} the date taken of **{len(writes)}** files"
               + (f" and only the file time of **{len(times)}**" if times else "") + ".")
    if any(p["source"] in ("takeout", "quicktime") for p in writes) or a.set or a.shift:
        out.append(f"Local times use {zone.label}.")
    out.append("")
    if todo:
        out.append("| File | Date now | New date | From | Written as |\n|---|---|---|---|---|")
        for p, _ in todo[:a.limit]:
            old = f"{p['old']:%Y-%m-%d %H:%M:%S}" if p["old"] else "none"
            new = f"{p['new']:%Y-%m-%d %H:%M:%S}"
            src = {"set": "--set", "shift": "--shift " + (a.shift or "")}.get(p["source"],
                                                                         pk.SOURCE_LABELS.get(p["source"], p["source"]))
            wr = ", ".join(p.get("done") or []) if a.apply else p["write_as"]
            if p.get("error"):
                wr = "FAILED: " + p["error"]
            out.append(f"| {pk.md_escape(os.path.basename(p['path']))} | {old} | {new} | {pk.md_escape(src)} | "
                       f"{pk.md_escape(wr or 'nothing (already set)')} |")
        if len(todo) > a.limit:
            out.append(f"\n... and {len(todo) - a.limit} more (`--limit {len(todo)}` or `--json` to see all).")
        out.append("")
    notes = [p for p, _ in todo if p.get("note") and not p["note"].startswith("stored as UTC")]
    if notes:
        out.append("### Notes\n")
        for p in notes[:a.limit]:
            out.append(f"- {os.path.basename(p['path'])}: {p['note']}")
        out.append("")
    only_time = [p for p, _ in todo if p["action"] == "write" and p["write_as"].startswith("file time only")]
    if only_time:
        n = len(only_time)
        out.append(f"**{n} {'file' if n == 1 else 'files'} can only get a file time**, not a date inside the file "
                   f"(scans and other files with EXIF but no date-taken field, HEIC, TIFF or RAW without one, "
                   f"GIF, AVI, MKV...). Use `--use-mtime` with scan.py and organize.py so they read that file time. Photo apps that read the file "
                   f"time will sort them right; apps that read only EXIF will not.\n")
    skipped = {}
    for p, _ in plans:
        if not p["action"]:
            skipped[p["reason"]] = skipped.get(p["reason"], 0) + 1
    if skipped:
        out.append("### Left alone\n")
        for r, n in sorted(skipped.items(), key=lambda kv: -kv[1]):
            out.append(f"- {n} {'file' if n == 1 else 'files'}: {r}")
        out.append("")
    failed = [p for p, _ in todo if p.get("error")]
    if failed:
        out.append(f"**{len(failed)} files failed** (see the table); they were not changed.\n")
    if a.apply and journal:
        out.append(f"Undo journal: `{journal.path}` ({journal.count} changes). "
                   f"Undo everything: `{pk.undo_command(journal.path)}`.")
    elif not a.apply and todo:
        out.append("Nothing was changed. Run the same command with `--apply` to write these dates.")
    elif not todo:
        out.append("Nothing to change.")
    return "\n".join(out)


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
