#!/usr/bin/env python3
"""Sort photos and videos into folders by date taken (2021/2021-03, ...), optionally renaming them.

Copies by default (the originals stay where they are); --move moves instead. Without --apply it only
shows the plan. Live Photo / Motion Photo videos, .xmp and .aae sidecars travel with their photo and
get the same new name. A file that is already at the destination with the same content is skipped;
a different file with the same name gets a -1, -2... suffix. Nothing is ever overwritten.

Folder pattern tokens: {year} {month} {day} {month_name} {camera}. Rename tokens: {date} (2021-03-05),
{time} (12-34-56), {year} {month} {day} {hour} {minute} {second} {camera} {name} (original name
without extension). Files with no date go to "Unknown date/" (change with --unknown).

Examples:
  python3 scripts/organize.py ~/Downloads/Takeout --to ~/Pictures/Library            # preview
  python3 scripts/organize.py ~/Downloads/Takeout --to ~/Pictures/Library --apply
  python3 scripts/organize.py ~/DCIM --to ~/Pictures --pattern "{year}/{month}" --rename "{date} {time}" --move --apply
"""
import argparse
import collections
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photokit as pk  # noqa: E402

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
LIVE_PHOTO_EXT = {".heic", ".heif", ".jpg", ".jpeg"}
LIVE_VIDEO_EXT = {".mov", ".mp4"}


RESERVED = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", re.I)


def safe(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip().strip(".")
    if RESERVED.match(s):  # Windows can't open files with these names
        s = "_" + s
    return s or "_"


def fill(pattern, dt, meta, name):
    if dt is None:
        return None
    cam = " ".join(x for x in (meta.get("make"), meta.get("model")) if x).strip() or "Unknown camera"
    vals = {"year": f"{dt.year:04d}", "month": f"{dt.month:02d}", "day": f"{dt.day:02d}",
            "month_name": MONTHS[dt.month - 1], "date": dt.strftime("%Y-%m-%d"), "time": dt.strftime("%H-%M-%S"),
            "hour": f"{dt.hour:02d}", "minute": f"{dt.minute:02d}", "second": f"{dt.second:02d}",
            "camera": safe(cam), "name": name}
    try:
        return pattern.format(**vals)
    except (KeyError, IndexError) as ex:
        raise pk.Fail(f"Unknown token {ex} in {pattern!r}. Tokens: " + ", ".join("{" + k + "}" for k in vals))


RAW_EXT = {".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2", ".raf", ".pef", ".srw"}


def groups_in(files):
    """Group files that belong together and must keep one name: a RAW+JPEG pair, a Live Photo's still and
    video, and .xmp/.aae sidecars. -> list of (main, [companions]). Names match case-insensitively, each
    file joins one group only, and photos are handled before videos whatever the sort order."""
    by_dir = collections.defaultdict(list)
    for f in files:
        by_dir[os.path.dirname(f)].append(f)
    out = []
    for d, fs in by_dir.items():
        try:
            listing = os.listdir(d)
        except OSError:
            listing = []
        sidecars = collections.defaultdict(list)  # lower-case stem -> sidecar paths
        for name in sorted(listing):
            if os.path.splitext(name)[1].lower() in pk.SIDECAR_EXT:
                base = os.path.splitext(name)[0]
                sidecars[base.lower()].append(os.path.join(d, name))
        stems = collections.defaultdict(list)
        for f in fs:
            stems[os.path.splitext(os.path.basename(f))[0].lower()].append(f)

        def order(f):
            ext = os.path.splitext(f)[1].lower()
            return (0 if ext in RAW_EXT else 1 if pk.media_kind(f) == "photo" else 2, f)

        taken = set()
        for f in sorted(fs, key=order):
            if f in taken:
                continue
            name = os.path.basename(f)
            stem = os.path.splitext(name)[0]
            comps = []
            if pk.media_kind(f) == "photo":
                for g in sorted(stems[stem.lower()], key=order):
                    if g == f or g in taken:
                        continue
                    gext = os.path.splitext(g)[1].lower()
                    if pk.media_kind(g) == "photo" or (gext in LIVE_VIDEO_EXT and
                                                       os.path.splitext(name)[1].lower() in LIVE_PHOTO_EXT | RAW_EXT):
                        comps.append(g)
            for key in (stem.lower(), name.lower()):  # IMG.xmp and IMG.jpg.xmp
                for side in sidecars.get(key, []):
                    if side not in taken and side not in comps:
                        comps.append(side)
            taken.add(f)
            taken.update(comps)
            out.append((f, comps))
    return out


def same_content(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        return pk.sha256_file(a) == pk.sha256_file(b)
    except OSError:
        return False


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("paths", nargs="+", help="photo/video files or folders (searched recursively)")
    ap.add_argument("--to", required=True, help="destination folder (created if needed)")
    ap.add_argument("--pattern", default="{year}/{year}-{month}", help='folder pattern (default "{year}/{year}-{month}")')
    ap.add_argument("--rename", help='new file name pattern without extension, e.g. "{date} {time}"')
    ap.add_argument("--unknown", default="Unknown date", help='folder for files with no date (default "Unknown date")')
    ap.add_argument("--move", action="store_true", help="move instead of copy")
    ap.add_argument("--use-mtime", action="store_true",
                    help="use the file's modified time when nothing better exists (often the copy date)")
    ap.add_argument("--tz", help="time zone for UTC times: Area/City or +HH:MM (default: this computer's)")
    ap.add_argument("--apply", action="store_true", help="copy or move the files (default: preview only)")
    ap.add_argument("--journal", help="undo journal path (default: .photo-date-fixer/ in the destination)")
    ap.add_argument("--limit", type=int, default=25, help="rows to list in the report (default 25)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    zone = pk.Zone(a.tz)
    dest = os.path.abspath(os.path.expanduser(a.to))
    for p in a.paths:
        ap_ = os.path.abspath(os.path.expanduser(p))
        if os.path.isdir(ap_) and dest == ap_:
            raise pk.Fail("The destination is the same folder as the source. Pick a new folder for --to.")
        if ap_.startswith(dest + os.sep):
            raise pk.Fail(f"{p} is inside the destination {dest}. Organize it into a folder outside it, "
                          f"or pick a destination that doesn't contain the photos.")
    files = [f for f in pk.walk_media(a.paths) if not os.path.abspath(f).startswith(dest + os.sep)]
    takeout = pk.TakeoutIndex()
    planned = set()
    plans = []
    for main_file, comps in groups_in(files):
        meta = pk.read_meta(main_file)
        tk = takeout.find(main_file)
        cands = pk.candidates(meta, zone, (tk[0], tk[1]) if tk[0] else None, a.use_mtime)
        b = pk.best(cands)
        dt = b["local"] if b else None
        stem, ext = os.path.splitext(os.path.basename(main_file))
        folder = fill(a.pattern, dt, meta, stem) if dt else a.unknown
        folder = os.path.join(dest, *[safe(x) for x in folder.replace("\\", "/").split("/") if x])
        new_stem = safe(fill(a.rename, dt, meta, stem)) if (a.rename and dt) else stem
        # pick a free name for the whole group
        n = 0
        while True:
            cand_stem = new_stem if n == 0 else f"{new_stem}-{n}"
            targets = [(main_file, os.path.join(folder, cand_stem + ext))]
            owners = [main_file] + [c for c in comps if pk.media_kind(c)]
            for c in comps:
                cbase = os.path.basename(c)
                owner = next((o for o in owners if o != c and
                              cbase.lower().startswith(os.path.basename(o).lower() + ".")), None)
                if owner:  # IMG.jpg.xmp style: keep the owner's extension in the sidecar name
                    obase = os.path.basename(owner)
                    targets.append((c, os.path.join(folder, cand_stem + os.path.splitext(obase)[1]
                                                    + cbase[len(obase):])))
                else:
                    targets.append((c, os.path.join(folder, cand_stem + os.path.splitext(c)[1])))
            clash = False
            dup = True
            for src, dst in targets:
                key = dst.lower()
                if key in planned:
                    clash, dup = True, False
                    break
                if os.path.exists(dst):
                    clash = True
                    if not same_content(src, dst):
                        dup = False
                else:
                    dup = False
            if not clash:
                break
            if dup:
                break
            n += 1
        status = "already there" if clash and dup else ("move" if a.move else "copy")
        for _, dst in targets:
            planned.add(dst.lower())
        plans.append({"source": main_file, "companions": comps, "targets": targets, "date": dt,
                      "from": b["source"] if b else None, "status": status, "renamed": n > 0})

    journal = None
    errors = []
    if a.apply:
        os.makedirs(dest, exist_ok=True)
        journal = pk.Journal(a.journal or pk.default_journal_path(dest, "organize"), "organize.py", argv)
        for p in plans:
            if p["status"] == "already there":
                continue
            for src, dst in p["targets"]:
                try:
                    d = os.path.dirname(dst)
                    if not os.path.isdir(d):
                        made = []
                        x = d
                        while not os.path.isdir(x):
                            made.append(x)
                            x = os.path.dirname(x)
                        os.makedirs(d)
                        for m in reversed(made):
                            journal.add({"op": "mkdir", "path": m})
                    if os.path.exists(dst):
                        raise OSError(f"{dst} appeared during the run; not overwritten")
                    if a.move:
                        shutil.move(src, dst)
                        journal.add({"op": "move", "src": os.path.abspath(src), "dst": dst})
                    else:
                        shutil.copy2(src, dst)
                        journal.add({"op": "copy", "src": os.path.abspath(src), "dst": dst,
                                     "size": os.path.getsize(dst)})
                except OSError as ex:
                    errors.append((src, str(ex)))
        journal.close()

    if a.json:
        pk.out_json({"applied": a.apply, "destination": dest, "journal": journal.path if journal else None,
                     "plans": plans, "errors": errors})
        return 0
    print(report(plans, a, dest, journal, errors))
    return 0


def report(plans, a, dest, journal, errors):
    out = []
    act = [p for p in plans if p["status"] != "already there"]
    there = [p for p in plans if p["status"] == "already there"]
    nfiles = sum(len(p["targets"]) for p in act)
    verb = ("Moved" if a.move else "Copied") if a.apply else ("Would move" if a.move else "Would copy")
    out.append("## Organize photos: " + ("done" if a.apply else "preview (nothing changed yet)") + "\n")
    out.append(f"{verb} **{nfiles}** files ({len(act)} photos/videos plus "
               f"{nfiles - len(act)} Live Photo {'video or sidecar' if nfiles - len(act) == 1 else 'videos and sidecars'})"
               f" into `{dest}`."
               if nfiles != len(act) else f"{verb} **{nfiles}** files into `{dest}`.")
    if there:
        out.append(f"{len(there)} are already there with the same content and were skipped.")
    unknown = [p for p in act if p["date"] is None]
    if unknown:
        out.append(f"**{len(unknown)} have no date** and go to `{a.unknown}/`. Run scan.py on them, or "
                   f"fix_dates.py with `--set` or `--from mtime` first.")
    renamed = [p for p in act if p["renamed"]]
    if renamed:
        out.append(f"{len(renamed)} got a -1, -2... suffix because a different file already had that name.")
    out.append("")
    counts = collections.Counter(os.path.relpath(os.path.dirname(p["targets"][0][1]), dest) for p in act)
    if counts:
        out.append("| Folder | Photos/videos |\n|---|---|")
        for folder, n in sorted(counts.items())[:a.limit * 2]:
            out.append(f"| {pk.md_escape(folder)} | {n} |")
        if len(counts) > a.limit * 2:
            out.append(f"| ... {len(counts) - a.limit * 2} more folders | |")
        out.append("")
    if act:
        out.append("Examples:\n")
    for p in act[:min(a.limit, 10)]:
        src = os.path.basename(p["source"])
        dst = os.path.relpath(p["targets"][0][1], dest)
        extra = f" (+ {', '.join(os.path.basename(c) for c in p['companions'])})" if p["companions"] else ""
        frm = pk.SOURCE_LABELS.get(p["from"], "no date")
        out.append(f"- {src}{extra} → {dst} ({frm})")
    out.append("")
    if errors:
        out.append(f"**{len(errors)} files failed:**")
        for s, e in errors[:a.limit]:
            out.append(f"- {s}: {e}")
        out.append("")
    if a.apply and journal:
        out.append(f"Undo journal: `{journal.path}`. Undo: `{pk.undo_command(journal.path)}`.")
        if not a.move:
            out.append("The originals were not touched. Check the new folders before deleting anything.")
    elif not a.apply:
        out.append("Nothing was changed. Run the same command with `--apply` to " + ("move" if a.move else "copy")
                   + " the files.")
    return "\n".join(out)


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
