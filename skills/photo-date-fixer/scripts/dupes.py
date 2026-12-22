#!/usr/bin/env python3
"""Find duplicate photos and videos (byte-for-byte identical), and optionally move the extra copies aside.

Files are compared by size, then by a SHA-256 hash of the whole file, so only true copies match
(different sizes, edits or re-compressed versions never count). In each group one copy is kept: the one
with a date taken inside it, outside a Google Takeout album folder (albums repeat the "Photos from YYYY"
files), without "copy" or "(1)" in its name, then the oldest. Nothing is ever deleted: --move-to moves
the extra copies into a folder you can review and empty yourself.

--similar also lists likely duplicates that are NOT identical (same date taken to the second and same
pixel size, e.g. a re-saved or "storage saver" copy). Those are only listed, never moved.

Examples:
  python3 scripts/dupes.py ~/Pictures                                  # report only
  python3 scripts/dupes.py ~/Downloads/Takeout --move-to ~/Pictures/Duplicates          # preview
  python3 scripts/dupes.py ~/Downloads/Takeout --move-to ~/Pictures/Duplicates --apply
"""
import argparse
import collections
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photokit as pk  # noqa: E402

TAKEOUT_YEAR = re.compile(r"^Photos from \d{4}$|^Fotos (?:de|von|van) \d{4}$|^Photos de \d{4}$", re.I)
COPY_MARK = re.compile(r"(\(\d+\)|[ _-]copy\b|\bcopy of\b|[ _-]kopie\b|[ _-]copie\b|~\d+$|-\d$)", re.I)


def keeper_score(path, meta):
    """Lower is better."""
    parent = os.path.basename(os.path.dirname(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    has_date = bool(meta.get("exif_DateTimeOriginal") or meta.get("qt_apple") or meta.get("mvhd_utc"))
    return (0 if has_date else 1,
            0 if TAKEOUT_YEAR.match(parent) else 1,
            1 if COPY_MARK.search(stem) else 0,
            meta.get("mtime") or 0,
            len(path), path)


def find_groups(files):
    by_size = collections.defaultdict(list)
    for f in files:
        try:
            by_size[os.path.getsize(f)].append(f)
        except OSError:
            pass
    groups, skipped = [], []
    for size, fs in by_size.items():
        if len(fs) < 2 or size == 0:
            continue
        quick = collections.defaultdict(list)
        for f in fs:
            try:
                quick[pk.sha256_file(f, limit=1 << 16)].append(f)
            except OSError:
                skipped.append(f)
        for qs in quick.values():
            if len(qs) < 2:
                continue
            full = collections.defaultdict(list)
            for f in qs:
                try:
                    full[pk.sha256_file(f)].append(f)
                except OSError:
                    skipped.append(f)
            for h, same in full.items():
                if len(same) > 1:
                    groups.append((size, h, same))
    return groups, skipped


def similar_groups(files, exact_members, zone):
    """Same date taken (to the second) and same pixel size, different bytes."""
    key = collections.defaultdict(list)
    for f in files:
        meta = pk.read_meta(f)
        c = pk.candidates(meta, zone)
        inside = next((x for x in c if x["source"] in ("exif", "quicktime-apple", "quicktime")), None)
        if not inside:
            continue
        k = (inside["local"], meta.get("width"), meta.get("height"), meta["kind"])
        key[k].append(f)
    out = []
    for k, fs in key.items():
        if len(fs) > 1 and not all(f in exact_members for f in fs):
            out.append((k, fs))
    return out


def common_root(paths):
    try:
        return os.path.commonpath([os.path.abspath(p) for p in paths])
    except ValueError:
        return None


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("paths", nargs="+", help="photo/video files or folders (searched recursively)")
    ap.add_argument("--move-to", help="folder to move the extra copies into (keeps their folder structure)")
    ap.add_argument("--similar", action="store_true", help="also list near-duplicates (same date taken and size)")
    ap.add_argument("--tz", help="time zone for UTC times (only used with --similar)")
    ap.add_argument("--apply", action="store_true", help="move the extra copies (default: preview only)")
    ap.add_argument("--journal", help="undo journal path (default: .photo-date-fixer/ in the --move-to folder)")
    ap.add_argument("--limit", type=int, default=20, help="groups to list in the report (default 20)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    if a.apply and not a.move_to:
        raise pk.Fail("--apply needs --move-to FOLDER. This script never deletes files.")
    move_to = os.path.abspath(os.path.expanduser(a.move_to)) if a.move_to else None
    files = [f for f in pk.walk_media(a.paths) if not (move_to and os.path.abspath(f).startswith(move_to + os.sep))]
    groups, unreadable = find_groups(files)
    root = common_root([os.path.expanduser(p) for p in a.paths]) or ""
    if root and os.path.isfile(root):
        root = os.path.dirname(root)
    result = []
    for size, h, same in groups:
        metas = {f: pk.read_meta(f) for f in same}
        ordered = sorted(same, key=lambda f: keeper_score(f, metas[f]))
        result.append({"size": size, "sha256": h, "keep": ordered[0], "extra": ordered[1:]})
    result.sort(key=lambda g: -g["size"] * len(g["extra"]))
    wasted = sum(g["size"] * len(g["extra"]) for g in result)
    moves = []  # (source, destination, is the Takeout JSON of the file before it)

    def dest_for(path):
        rel = os.path.relpath(os.path.abspath(path), root) if root else os.path.basename(path)
        if rel.startswith(".."):
            rel = os.path.basename(path)
        return os.path.join(move_to, rel) if move_to else None

    takeout = pk.TakeoutIndex()
    extras = {f for g in result for f in g["extra"]}
    # JSONs still needed by a file that stays (other media next to an extra copy may share its JSON).
    # Looked up once per file: asking per extra copy was cubic in a big album.
    extra_dirs = {os.path.dirname(f) for f in extras}
    kept_json = {takeout.find(o)[0] for o in files if o not in extras and os.path.dirname(o) in extra_dirs}
    for g in result:
        for f in g["extra"]:
            moves.append((f, dest_for(f), False))
            tj = takeout.find(f)[0]
            if tj and os.path.basename(tj).lower().startswith(os.path.basename(f).lower()) and tj not in kept_json:
                # the extra copy's own Takeout JSON goes with it (never a JSON shared with another file)
                moves.append((tj, dest_for(tj), True))
    n_extra = sum(1 for m in moves if not m[2])
    journal, errors = None, []
    if a.apply and moves:
        journal = pk.Journal(a.journal or pk.default_journal_path(move_to, "dupes"), "dupes.py", argv)
        for src, dst, _side in moves:
            try:
                if os.path.exists(dst):
                    base, ext = os.path.splitext(dst)
                    n = 1
                    while os.path.exists(f"{base}-{n}{ext}"):
                        n += 1
                    dst = f"{base}-{n}{ext}"
                d = os.path.dirname(dst)
                if not os.path.isdir(d):
                    made, x = [], d
                    while not os.path.isdir(x):
                        made.append(x)
                        x = os.path.dirname(x)
                    os.makedirs(d)
                    for m in reversed(made):
                        journal.add({"op": "mkdir", "path": m})
                shutil.move(src, dst)
                journal.add({"op": "move", "src": os.path.abspath(src), "dst": dst})
            except OSError as ex:
                errors.append((src, str(ex)))
        journal.close()
    exact_members = {f for g in result for f in [g["keep"]] + g["extra"]}
    sims = similar_groups(files, exact_members, pk.Zone(a.tz)) if a.similar else []

    if a.json:
        pk.out_json({"files": len(files), "groups": result, "extra_copies": n_extra, "wasted_bytes": wasted,
                     "applied": a.apply, "moved_to": move_to, "journal": journal.path if journal else None,
                     "errors": errors, "unreadable": unreadable, "similar": [{"date": k[0], "width": k[1], "height": k[2], "files": fs}
                                                   for k, fs in sims]})
        return 0

    def rel(p):
        return os.path.relpath(p, root) if root and os.path.abspath(p).startswith(root + os.sep) else p

    out = ["## Duplicate photos and videos\n"]
    out.append(f"Checked {len(files)} files. Found **{len(result)} {'group' if len(result) == 1 else 'groups'} of "
               f"identical files** with **{n_extra} extra {'copy' if n_extra == 1 else 'copies'}** using "
               f"{pk.human_size(wasted)}.\n")
    if result:
        out.append("| Keep | Extra copies | Size each |\n|---|---|---|")
        for g in result[:a.limit]:
            out.append(f"| {pk.md_escape(rel(g['keep']))} | {pk.md_escape('; '.join(rel(x) for x in g['extra']))} | "
                       f"{pk.human_size(g['size'])} |")
        if len(result) > a.limit:
            out.append(f"\n... and {len(result) - a.limit} more groups (`--json` for all).")
        out.append("")
    if a.similar and not sims:
        out.append("No near-duplicates found (same date taken and size, different bytes).\n")
    if sims:
        out.append(f"### Possible duplicates that are not identical ({len(sims)} groups, listed only)\n")
        for k, fs in sims[:a.limit]:
            out.append(f"- {k[0]:%Y-%m-%d %H:%M:%S}: " + "; ".join(rel(f) for f in fs))
        out.append("\nThese have the same date taken and size but different bytes (edited, re-saved or a "
                   "smaller copy). Look at them before removing any.\n")
    if unreadable:
        out.append(f"{len(unreadable)} files could not be read and were skipped: "
                   + "; ".join(rel(f) for f in unreadable[:a.limit]) + "\n")
    if errors:
        out.append(f"**{len(errors)} moves failed:**")
        out += [f"- {s}: {e}" for s, e in errors[:a.limit]]
        out.append("")
    if moves and not a.move_to:
        out.append("Nothing was changed. To set the extra copies aside, add `--move-to FOLDER` (preview) "
                   "and then `--apply`. Nothing is deleted.")
    elif moves and not a.apply:
        out.append(f"Nothing was changed. With `--apply` the {n_extra} extra "
                   f"{'copy moves' if n_extra == 1 else 'copies move'} into `{move_to}` (with their own Takeout "
                   f"JSON files, if any).")
    elif a.apply and journal:
        n = n_extra - sum(1 for src, _ in errors if not src.lower().endswith(".json"))
        out.append(f"Moved {n} extra {'copy' if n == 1 else 'copies'} into `{move_to}`. Review that folder, then "
                   f"delete it yourself when you are sure. Undo: `{pk.undo_command(journal.path)}`.")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
