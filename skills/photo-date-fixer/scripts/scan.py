#!/usr/bin/env python3
"""Scan photo and video folders and report what is wrong with their dates. Changes nothing.

For every photo and video it reads the date taken from EXIF, the video header, a Google Takeout
JSON sidecar or the file name, and reports: files with no date taken, files whose date lives only in a
Takeout JSON (so apps show the download date), sources that disagree, camera clocks that were never
set, dates by year, and the next script to run.

Examples:
  python3 scripts/scan.py ~/Downloads/Takeout
  python3 scripts/scan.py ~/Pictures/Phone --tz America/Denver
  python3 scripts/scan.py photo.jpg video.mp4 --files
  python3 scripts/scan.py ~/Downloads/takeout-20260101T120000Z-001.zip   # zips go to takeout.py's preview
"""
import argparse
import collections
import datetime as _dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photokit as pk  # noqa: E402

UNSET_CLOCK_DAYS = {(1970, 1, 1), (1980, 1, 1), (2000, 1, 1), (2001, 1, 1), (2002, 1, 1), (2004, 1, 1),
                    (2005, 1, 1), (2010, 1, 1), (2015, 1, 1), (2016, 1, 1)}


def zone_hint(meta, cands, b, tk):
    """Why this file may have been taken in a different time zone than the one used, or None."""
    if not b:
        return None
    if b["source"] in ("takeout", "quicktime"):  # converted from UTC with --tz
        fn = next((c for c in cands if c["source"] == "filename" and not c.get("date_only")), None)
        if fn:
            d = (fn["local"] - b["local"]).total_seconds()
            if 60 < abs(d) <= 15 * 3600 and min(abs(d) % 1800, 1800 - abs(d) % 1800) < 90:
                return f"file name time is {d / 3600:+g} h from the converted time"
    gps = meta.get("gps")
    if not gps and tk:
        gps = pk.takeout_times(tk[1])[1]
    if gps and b.get("offset") is not None:
        implied = gps[1] / 15 * 60  # minutes east of UTC from longitude, roughly
        if abs(implied - b["offset"]) > 180:
            return f"location {gps[0]:.2f}, {gps[1]:.2f} is far from UTC{pk.fmt_offset(b['offset'])}"
    return None


def analyze(paths, zone, use_mtime=False):
    takeout = pk.TakeoutIndex()
    files = []
    for path in pk.walk_media(paths):
        meta = pk.read_meta(path)
        tk = takeout.find(path)
        tk_tuple = (tk[0], tk[1]) if tk[0] else None
        cands = pk.candidates(meta, zone, tk_tuple, use_mtime)
        b = pk.best(cands)
        rec = {
            "path": path, "kind": meta["kind"], "format": meta.get("format"), "size": meta.get("size", 0),
            "best": b, "sources": [c["source"] for c in cands], "takeout_json": tk[0], "takeout_how": tk[2],
            "has_exif_date": any(c["source"] == "exif" for c in cands),
            "embedded": any(c["source"] in ("exif", "quicktime-apple", "quicktime") for c in cands),
            "conflicts": pk.conflicts(cands), "errors": meta["errors"], "write_as": pk.how_written(meta),
            "mtime": meta.get("mtime"),
            "zone_hint": zone_hint(meta, cands, b, tk_tuple),
        }
        files.append(rec)
    return files, takeout


def summarize(files, takeout_dirs):
    s = collections.OrderedDict()
    s["files"] = len(files)
    s["photos"] = sum(1 for f in files if f["kind"] == "photo")
    s["videos"] = sum(1 for f in files if f["kind"] == "video")
    s["bytes"] = sum(f["size"] for f in files)
    by_source = collections.Counter((f["best"] or {}).get("source", "none") for f in files)
    s["date_source"] = dict(by_source.most_common())
    s["no_date"] = [f["path"] for f in files if not f["best"]]
    s["only_outside_file"] = [f["path"] for f in files if f["best"] and not f["embedded"]]
    s["takeout_matched"] = sum(1 for f in files if f["takeout_json"])
    s["takeout_unmatched"] = [f["path"] for f in files if not f["takeout_json"] and not f["embedded"]
                              and os.path.dirname(f["path"]) in takeout_dirs]
    s["conflicts"] = [f for f in files if f["conflicts"]]
    s["unset_clock"] = [f["path"] for f in files if f["best"] and
                        (f["best"]["local"].year, f["best"]["local"].month, f["best"]["local"].day) in UNSET_CLOCK_DAYS
                        and f["best"]["local"].hour == 0]
    mt = []
    for f in files:
        if f["best"] and f["mtime"]:
            if abs((_dt.datetime.fromtimestamp(f["mtime"]) - f["best"]["local"]).total_seconds()) > 86400 * 1.5:
                mt.append(f["path"])
    s["mtime_off"] = mt
    s["zone_hints"] = [f for f in files if f["zone_hint"]]
    s["errors"] = [(f["path"], e) for f in files for e in f["errors"]]
    years = collections.Counter(f["best"]["local"].year if f["best"] else "unknown" for f in files)
    s["years"] = sorted(years.items(), key=lambda kv: (kv[0] == "unknown", kv[0] if kv[0] != "unknown" else 0))
    outside = set(s["only_outside_file"])
    s["write_as"] = dict(collections.Counter(f["write_as"] for f in files if f["path"] in outside))
    return s


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def q(p):
    return f'"{p}"' if " " in p else p


def report(files, s, paths, zone, limit):
    out = []
    target = q(paths[0]) if len(paths) == 1 else " ".join(q(p) for p in paths)
    out.append("## Photo date scan\n")
    out.append(f"Scanned **{s['files']}** files ({plural(s['photos'], 'photo', 'photos')}, "
               f"{plural(s['videos'], 'video', 'videos')}, "
               f"{pk.human_size(s['bytes'])}). UTC times are shown in {zone.label}.\n")
    if not files:
        out.append("No photos or videos found. Supported: " + ", ".join(sorted(pk.MEDIA_EXT)) + ".")
        return "\n".join(out)
    out.append("| Where the date taken comes from | Files |\n|---|---|")
    for src, n in s["date_source"].items():
        out.append(f"| {pk.SOURCE_LABELS.get(src, 'no date found')} | {n} |")
    out.append("")
    if s["takeout_matched"] or s["takeout_unmatched"]:
        out.append(f"Google Takeout: {s['takeout_matched']} files matched to their JSON sidecar"
                   + (f", {len(s['takeout_unmatched'])} with no date inside and no JSON" if s["takeout_unmatched"] else "")
                   + ".\n")
    issues, fixes = [], []
    n = len(s["only_outside_file"])
    if n:
        kinds = ", ".join(f"{v} by {k}" for k, v in s["write_as"].items())
        issues.append(f"**{plural(n, 'file has', 'files have')} no date taken stored inside the file** (only in a Takeout JSON or the "
                      f"file name), so photo apps sort them by the download or copy date. fix_dates.py can write "
                      f"it: {kinds}.")
        fixes.append(f"Preview: `python3 scripts/fix_dates.py {target} --file-times` (writes the missing dates and "
                     f"fixes every file time), then add `--apply`.")
    if s["no_date"]:
        issues.append(f"**{plural(len(s['no_date']), 'file has', 'files have')} no date anywhere** (no EXIF, no JSON, no date in the name). "
                      f"Options: the file's modified time (`--from mtime`, often the copy date), or a date you know "
                      f"(`--set \"1998-07-04 12:00\"` for scans of old prints).")
        fixes.append(f"Check their modified times first: `python3 scripts/scan.py {target} --use-mtime --files`.")
    if s["conflicts"]:
        issues.append(f"**{plural(len(s['conflicts']), 'file has', 'files have')} sources that disagree by more than a day** "
                      f"(see the table below). The file's own EXIF wins unless you say otherwise.")
    if s["unset_clock"]:
        issues.append(f"**{len(s['unset_clock'])} files are dated midnight on a New Year's Day like 2000-01-01**: "
                      f"usually a camera whose clock was never set. If you know the right date, use "
                      f"`fix_dates.py --shift` or `--set` on just those files.")
    if s["takeout_unmatched"]:
        issues.append(f"**{plural(len(s['takeout_unmatched']), 'file', 'files')} in Takeout folders have no date inside and no "
                      f"matching JSON.** If the export "
                      f"came as several zip files, a photo and its JSON can land in different zips: extract them all into "
                      f"the same folder, or run takeout.py on the zips instead, which matches them across zips.")
    if s["mtime_off"]:
        issues.append(f"{plural(len(s['mtime_off']), 'file has', 'files have')} a modified time more than a day away from their date taken, "
                      f"so folders sorted by date look wrong.")
        if not n:
            fixes.append(f"Set file times to the date taken: `python3 scripts/fix_dates.py {target} --file-times-only`, "
                         f"then add `--apply`.")
    if s["zone_hints"]:
        k = len(s["zone_hints"])
        issues.append(f"**{plural(k, 'file', 'files')} may have been taken in another time zone** than {zone.label} "
                      f"(see the list below). Ask where they were taken, then run fix_dates.py on just those files "
                      f"with `--tz Area/City` for that place.")
    if s["errors"]:
        issues.append(f"{len(s['errors'])} files could not be read fully (damaged or truncated?).")
    if issues:
        out.append("### Issues found\n")
        out += [f"- {i}" for i in issues]
        out.append("")
    else:
        out.append("No date problems found.\n")
    fixes.append(f"Find exact duplicates: `python3 scripts/dupes.py {target}`.")
    fixes.append(f"Sort into year/month folders: `python3 scripts/organize.py {target} --to ~/Pictures/Sorted`.")
    out.append("### Suggested next steps\n")
    out += [f"{i}. {f}" for i, f in enumerate(fixes, 1)]
    out.append("")
    out.append("### Files by year\n")
    out.append("| Year | Files |\n|---|---|")
    for y, c in s["years"]:
        out.append(f"| {y} | {c} |")
    out.append("")

    def show(title, items):
        if not items:
            return
        out.append(f"### {title} ({len(items)})\n")
        for p in items[:limit]:
            out.append(f"- {md_path(p, paths)}")
        if len(items) > limit:
            out.append(f"- ... and {len(items) - limit} more (`--limit {len(items)}` or `--json` for all)")
        out.append("")

    show("No date found", s["no_date"])
    if s["conflicts"]:
        out.append(f"### Sources that disagree ({len(s['conflicts'])})\n")
        out.append("| File | Used | Other source |\n|---|---|---|")
        for f in s["conflicts"][:limit]:
            b = f["best"]
            others = "; ".join(f"{pk.SOURCE_LABELS[c['source']]}: {c['local']:%Y-%m-%d %H:%M}" for c in f["conflicts"])
            out.append(f"| {pk.md_escape(md_path(f['path'], paths))} | {pk.SOURCE_LABELS[b['source']]}: "
                       f"{b['local']:%Y-%m-%d %H:%M} | {pk.md_escape(others)} |")
        out.append("")
    if s["zone_hints"]:
        out.append(f"### Maybe another time zone ({len(s['zone_hints'])})\n")
        for f in s["zone_hints"][:limit]:
            out.append(f"- {md_path(f['path'], paths)}: {f['zone_hint']}")
        out.append("")
    show("Camera clock probably never set", s["unset_clock"])
    show("In a Takeout folder but no JSON found", s["takeout_unmatched"])
    if s["errors"]:
        out.append(f"### Could not read ({len(s['errors'])})\n")
        for p, e in s["errors"][:limit]:
            out.append(f"- {md_path(p, paths)}: {e}")
        out.append("")
    return "\n".join(out)


def md_path(p, roots):
    for r in roots:
        r = os.path.expanduser(r)
        if os.path.isdir(r) and os.path.abspath(p).startswith(os.path.abspath(r) + os.sep):
            return os.path.relpath(p, r)
    return p


def file_table(files, paths):
    rows = ["| File | Date taken | From | Note |", "|---|---|---|---|"]
    for f in files:
        b = f["best"]
        if b:
            off = pk.fmt_offset(b.get("offset"))
            rows.append(f"| {pk.md_escape(md_path(f['path'], paths))} | {b['local']:%Y-%m-%d %H:%M:%S}"
                        f"{(' ' + off) if off else ''} | {pk.SOURCE_LABELS[b['source']]} | "
                        f"{pk.md_escape(b.get('note') or '')} |")
        else:
            rows.append(f"| {pk.md_escape(md_path(f['path'], paths))} | none | | {'; '.join(f['errors'])} |")
    return "\n".join(rows)


def is_zips(paths):
    """Only zips, or one folder that holds Takeout zips and nothing unzipped yet?"""
    paths = [os.path.expanduser(p) for p in paths]
    if all(p.lower().endswith(".zip") and os.path.isfile(p) for p in paths):
        return True
    if len(paths) == 1 and os.path.isdir(paths[0]):
        zips = any(n.lower().startswith("takeout-") and n.lower().endswith(".zip") for n in os.listdir(paths[0]))
        return zips and next(pk.walk_media(paths), None) is None
    return False


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("paths", nargs="*", help="photo/video files or folders (searched recursively)")
    ap.add_argument("--tz", help="time zone for UTC times (Takeout JSON, Android videos): Area/City or +HH:MM. "
                                 "Default: this computer's zone")
    ap.add_argument("--use-mtime", action="store_true", help="also consider the file's modified time as a last resort")
    ap.add_argument("--files", action="store_true", help="list every file with its date and source")
    ap.add_argument("--limit", type=int, default=20, help="examples to list per issue (default 20)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    if not a.paths:
        import find_files
        return find_files.main(["--json"] if a.json else [])
    if is_zips(a.paths):
        import takeout as tk
        return tk.main(a.paths + (["--tz", a.tz] if a.tz else []) + (["--json"] if a.json else [])
                       + ["--limit", str(a.limit)])
    zone = pk.Zone(a.tz)
    files, takeout = analyze(a.paths, zone, a.use_mtime)
    takeout_dirs = {d for d, e in takeout._dirs.items() if e}
    s = summarize(files, takeout_dirs)
    if a.json:
        s2 = dict(s)
        s2["conflicts"] = [{"path": f["path"], "used": f["best"], "others": f["conflicts"]} for f in s["conflicts"]]
        s2["time_zone"] = zone.label
        s2["zone_hints"] = [{"path": f["path"], "hint": f["zone_hint"]} for f in s["zone_hints"]]
        if a.files:
            s2["file_list"] = [{k: f[k] for k in ("path", "kind", "format", "best", "sources", "takeout_json",
                                                  "takeout_how", "write_as", "errors")} for f in files]
        pk.out_json(s2)
        return 0
    print(report(files, s, a.paths, zone, a.limit))
    if a.files and files:
        print("### Every file\n")
        print(file_table(files, a.paths))
    return 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
