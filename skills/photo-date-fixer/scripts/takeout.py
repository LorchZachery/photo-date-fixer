#!/usr/bin/env python3
"""Turn Google Takeout zips into dated photo folders, without unzipping anything first.

Give it one zip and it finds the other parts of the same export in that folder. It matches every photo to
its JSON across all parts, writes the missing dates (and GPS) into the new copies, keeps one copy of photos that are
repeated in albums, and sorts them into year and month folders. The zips are only read, never changed.

Without --apply this only shows the plan. If a run stops halfway, or a missing part turns up later, run the
same command again: it adds only what isn't there yet.

Examples:
  python3 scripts/takeout.py ~/Downloads/takeout-20260101T120000Z-001.zip                         # preview
  python3 scripts/takeout.py ~/Downloads/takeout-20260101T120000Z-001.zip --to ~/Pictures/Google --apply
  python3 scripts/takeout.py part1.zip part2.zip --to ~/Pictures/Google --tz America/Denver --apply
  python3 scripts/takeout.py ~/Downloads --to ~/Pictures/Google   # the newest export in that folder
"""
import argparse
import collections
import glob
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dupes  # noqa: E402
import fix_dates  # noqa: E402
import organize  # noqa: E402
import photokit as pk  # noqa: E402
import scan  # noqa: E402

# takeout-20260101T120000Z-001.zip, takeout-20260101T120000Z-3-001.zip, and a browser's " (1)" second download
PART = re.compile(r"^(takeout-\d{8}T\d{6}Z)((?:-\d+)?)-(\d{3,})(?: ?\(\d+\))?\.zip$", re.I)
GOOGLE_PHOTOS = re.compile(r"(^|/)Google (Ph|F)oto[^/]*/", re.I)
TRASH = re.compile(r"/(Trash|Bin|Papierkorb|Corbeille|Papelera|Cestino|Prullenbak)/[^/]+$", re.I)
READ_ERRORS = (zipfile.BadZipFile, zlib.error, OSError, EOFError, RuntimeError, NotImplementedError, ValueError)
UNKNOWN = "Unknown date"
IN_MEMORY = 32 << 20


# --------------------------------------------------------------------------- reading the zips

def find_parts(paths):
    """-> (zip paths, notes). One part brings in the others of the same export; a folder means its newest export."""
    out, notes = [], []
    for p in paths:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isdir(p):
            zips = [os.path.join(p, n) for n in os.listdir(p) if n.lower().endswith(".zip")]
            exports = sorted({m.group(1) for m in (PART.match(os.path.basename(z)) for z in zips) if m})
            if not exports:
                raise pk.Fail(f"No Google Takeout zips (takeout-DATE-001.zip) in {p}. For other zips, name each file.")
            if len(exports) > 1:
                notes.append(f"{p} holds {len(exports)} exports. This is the newest, `{exports[-1]}`; for another one, "
                             f"pass one of its zips.")
            out += [z for z in zips if os.path.basename(z).startswith(exports[-1] + "-")]
            continue
        if not os.path.isfile(p):
            raise pk.Fail(f"Not found: {p}")
        if p.lower().endswith((".tgz", ".tar.gz")):
            raise pk.Fail(f"{p} is a .tgz export. Unpack every part into one folder and run scan.py on it, or ask "
                          f"Google Takeout for .zip files.")
        if not p.lower().endswith(".zip"):
            raise pk.Fail(f"{p} is not a zip. For photos and folders use scan.py and fix_dates.py.")
        m = PART.match(os.path.basename(p))
        d = os.path.dirname(p)
        out += [os.path.join(d, n) for n in os.listdir(d)
                if (PART.match(n) or [None] * 2)[1] == m.group(1)] if m else [p]
    out = sorted(set(out), key=lambda z: (os.path.dirname(z), os.path.basename(z)))
    sets = collections.defaultdict(set)
    for z in out:
        m = PART.match(os.path.basename(z))
        if m:
            sets[m.group(1) + m.group(2)].add(int(m.group(3)))
    for name, nums in sorted(sets.items()):
        gone = [n for n in range(1, max(nums)) if n not in nums]
        if gone:
            notes.append(f"**Missing {'part' if len(gone) == 1 else 'parts'}** of `{name}`: "
                         + ", ".join(f"{n:03d}" for n in gone) + ". Download them into the same folder and run this again.")
    return out, notes


class ZipIndex(pk.TakeoutIndex):
    """TakeoutIndex over the names in several zips, as if they were unpacked into one folder."""

    def __init__(self):
        super().__init__()
        self.dirs = collections.defaultdict(dict)  # folder -> {file name: (zip, info)}

    def _names(self, d):
        return list(self.dirs.get(d, ()))

    def _load(self, path):
        d, name = os.path.split(path)
        z, info = self.dirs[d][name]
        return json.loads(z.read(info).decode("utf-8-sig")) if info.file_size < 5 << 20 else {}


class Item:
    """One photo or video inside a zip."""

    def __init__(self, z, info, path):
        self.z, self.info, self.path = z, info, path
        self.lookup = path          # the name its JSON goes by
        self.key = (info.CRC, info.file_size)
        self.copies = 1
        self.albums = set()

    def mtime(self):
        try:
            return time.mktime(self.info.date_time + (0, 0, -1))
        except (OverflowError, ValueError):
            return 0

    def read_meta(self):
        try:
            with self.z.open(self.info) as f:
                # A JPEG's date is at the start. Big videos are read in place too, not copied to the temp folder.
                if self.path.lower().endswith(tuple(pk.JPEG_EXT)) or self.info.file_size > IN_MEMORY:
                    return pk.read_meta_from(f, self.path, self.info.file_size, self.mtime())
                return pk.read_meta_from(io.BytesIO(f.read()), self.path, self.info.file_size, self.mtime())
        except READ_ERRORS as ex:
            return {"path": self.path, "kind": pk.media_kind(self.path), "size": self.info.file_size, "mtime": 0,
                    "errors": [f"damaged inside the zip ({ex})"], "unreadable": True}


def load(parts, with_trash=False):
    """-> (items to bring over, ZipIndex, stats). Byte-identical copies are merged into one item."""
    index = ZipIndex()
    raw, bad, other = [], [], collections.Counter()
    for p in parts:
        try:
            z = zipfile.ZipFile(p)
        except READ_ERRORS as ex:
            bad.append((p, str(ex)))
            continue
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            base = name.rsplit("/", 1)[-1]
            if not base or base.startswith(".") or name.startswith("__MACOSX/"):
                continue
            raw.append((z, info, name, base))
    if any(GOOGLE_PHOTOS.search(name) for _, _, name, _ in raw):  # leave photos in Drive, Chat... alone
        raw = [r for r in raw if GOOGLE_PHOTOS.search(r[2])]
    items, seen = [], {}
    for z, info, name, base in raw:
        d = os.path.dirname(name)
        if base.lower().endswith(".json"):
            index.dirs[d].setdefault(base, (z, info))
        elif not pk.media_kind(base):
            other[os.path.splitext(base)[1].lower() or "no extension"] += 1
        else:
            it = Item(z, info, name)
            if name in seen and it.key in seen[name]:
                continue  # the same part downloaded twice
            if name in seen:  # same name in two parts, different photo: keep both
                stem, ext = os.path.splitext(name)
                it.path = f"{stem}-{len(seen[name]) + 1}{ext}"
            seen.setdefault(name, set()).add(it.key)
            items.append(it)
    stats = {"bad_parts": bad, "other": other, "trash": 0, "album_copies": 0, "albums": set()}
    groups = collections.OrderedDict()
    for it in items:
        it.json = index.find(it.lookup)
        data = it.json[1] if isinstance(it.json[1], dict) else {}
        if not with_trash and (data.get("trashed") is True or TRASH.search(it.path)):
            stats["trash"] += 1
            continue
        it.year_folder = bool(dupes.TAKEOUT_YEAR.match(os.path.basename(os.path.dirname(it.path))))
        groups.setdefault(it.key if it.info.file_size else (it.path,), []).append(it)
    kept = []
    for same in groups.values():
        same.sort(key=lambda it: (pk.takeout_times(it.json[1])[0] is None, not it.year_folder, len(it.path), it.path))
        same[0].copies = len(same)
        stats["album_copies"] += len(same) - 1
        kept.append(same[0])
    return sorted(kept, key=lambda it: it.path), index, stats


# --------------------------------------------------------------------------- what an earlier run already did

def earlier_runs(dest):
    """-> {(crc, size): {"dst", "dated", "redo"}} from the undo journals in dest."""
    done = {}
    for j in sorted(glob.glob(os.path.join(glob.escape(dest), ".photo-date-fixer", "undo-takeout-*.jsonl*")),
                    key=pk.journal_time):
        if j.endswith(".undone"):
            continue
        last, ended = None, False
        with open(j, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    op = json.loads(line)
                except ValueError:
                    continue
                if op.get("op") == "copy" and "crc" in op:
                    last = done[(op["crc"], op["size"])] = {"dst": op["dst"], "dated": op["dated"], "redo": False}
                elif op.get("op") == "move" and "crc" in op:
                    last = done[(op["crc"], op["size"])] = {"dst": op["dst"], "dated": True, "redo": False}
                elif op.get("op") == "end":
                    ended = True
        if last and not ended:
            last["redo"] = True  # stopped while working on this one: its date may not be written yet
    return {k: v for k, v in done.items() if os.path.isfile(v["dst"])}


def file_key(path):
    crc = n = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                return crc, n
            crc = zlib.crc32(chunk, crc)
            n += len(chunk)


# --------------------------------------------------------------------------- the plan for one photo

OPTS = argparse.Namespace(set=None, shift=None, file_times_only=False, file_times=True, overwrite=False,
                          source="auto", no_gps=False)


def decide(it, meta, zone, no_gps):
    """-> (best date or None, fix_dates plan)."""
    tk = (it.json[0], it.json[1]) if it.json[0] else None
    cands = pk.candidates(dict(meta, path=it.lookup), zone, tk)
    b = pk.best(cands)
    OPTS.no_gps = no_gps
    p = fix_dates.plan_file(it.path, meta, cands, tk, OPTS, zone, None, None)
    if b and (not p["action"] or meta["errors"]):  # nothing to write inside, but sort order can still be right
        p.update(action="times", new=b["local"], source=b["source"], offset=b.get("offset"))
    it.hint = scan.zone_hint(meta, cands, b, tk)
    return b, p


class Names:
    """Free names in the destination, one for all files that belong together (Live Photo, RAW + JPEG)."""

    def __init__(self):
        self.taken = set()

    def pick(self, folder, stem, group):
        """-> ([target path per item], [already there?])."""
        n = 0
        while True:
            s = stem if n == 0 else f"{stem}-{n}"
            targets = [os.path.join(folder, s + os.path.splitext(it.path)[1]) for it in group]
            there = [os.path.isfile(t) and os.path.getsize(t) == it.key[1] and file_key(t) == it.key
                     for t, it in zip(targets, group)]
            if len({t.lower() for t in targets}) == len(targets) and all(
                    t.lower() not in self.taken and (same or not os.path.lexists(t)) for t, same in zip(targets, there)):
                self.taken.update(t.lower() for t in targets)
                return targets, there
            n += 1


def grouped(items):
    by_path = {it.path: it for it in items}
    for main_path, comps in organize.groups_in(sorted(by_path)):
        yield [by_path[main_path]] + [by_path[c] for c in comps]


class Progress:
    def __init__(self, total, verb):
        self.total, self.verb, self.n, self.last = total, verb, 0, time.time()

    def step(self, k=1):
        self.n += k
        if time.time() - self.last > 10:
            self.last = time.time()
            print(f"{self.verb} {self.n:,} of {self.total:,} files", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- doing it

def make_dirs(folder, journal):
    made = []
    d = folder
    while not os.path.isdir(d):
        made.append(d)
        d = os.path.dirname(d)
    os.makedirs(folder, exist_ok=True)
    for m in reversed(made):
        journal.add({"op": "mkdir", "path": m})


def unpack(it, dest):
    """Copy one file out of its zip to a hidden temporary file in dest. zipfile checks the CRC on the way."""
    fd, tmp = tempfile.mkstemp(prefix=".pdf-tmp-", dir=dest)
    try:
        with os.fdopen(fd, "wb") as out, it.z.open(it.info) as src:
            shutil.copyfileobj(src, out, 1 << 20)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)  # mkstemp makes private files; photos get normal permissions
        os.utime(tmp, (it.mtime(), it.mtime()))
        return tmp
    except BaseException:
        os.unlink(tmp)
        raise


def folder_for(dest, b, meta, stem, pattern):
    f = organize.fill(pattern, b["local"], meta, stem) if b else UNKNOWN
    return os.path.join(dest, *[organize.safe(x) for x in f.replace("\\", "/").split("/") if x])


def process(items, a, zone, dest, done, journal):
    """Plan every photo (journal None) or bring it over. -> one result dict per item."""
    names, results = Names(), []
    prog = Progress(len(items), "Copied" if journal else "Read")
    for group in grouped(items):
        prog.step(len(group))
        old = [done.get(it.key) for it in group]
        recs = [{"path": it.path, "name": os.path.basename(it.path), "zip": os.path.basename(it.z.filename),
                 "status": "already there", "target": o and o["dst"], "date": None, "source": None, "plan": None,
                 "hint": None, "error": None, "size": it.key[1]} for it, o in zip(group, old)]
        results += recs
        work = [k for k, (it, o) in enumerate(zip(group, old))
                if not o or o["redo"] or (not o["dated"] and pk.takeout_times(it.json[1])[0])]
        if not work:
            continue
        tmps, metas = {}, {}
        try:
            for k in work:
                it, o = group[k], old[k]
                try:
                    if o:
                        metas[k] = pk.read_meta(o["dst"])
                    elif journal:
                        tmps[k] = unpack(it, dest)
                        metas[k] = pk.read_meta(tmps[k])
                    else:
                        metas[k] = it.read_meta()
                except READ_ERRORS as ex:
                    if getattr(ex, "errno", None) == 28:
                        raise pk.Fail(f"The disk is full. Free some space, then run the same command to go on. ({dest})")
                    recs[k].update(status="failed", error=f"damaged inside the zip ({ex})")
                    continue
                if metas[k].get("unreadable"):
                    recs[k].update(status="failed", error=metas[k]["errors"][0])
            work = [k for k in work if recs[k]["status"] != "failed"]
            if not work:
                continue
            plans = {k: decide(group[k], metas[k], zone, a.no_gps) for k in work}
            main = min(work)
            anchor = next((o for o in old if o and o["dated"]), None)  # its partner is already in a dated folder
            stem = organize.safe(os.path.splitext(os.path.basename(group[main].path))[0])
            b = plans[main][0] or next((plans[k][0] for k in work if plans[k][0]), None)
            folder = folder_for(dest, b, metas[main], stem, a.pattern) if dest else ""
            if anchor:
                folder, stem = os.path.dirname(anchor["dst"]), os.path.splitext(os.path.basename(anchor["dst"]))[0]
            place = [k for k in work if not (old[k] and (old[k]["redo"] or not b))]
            targets, there = names.pick(folder, stem, [group[k] for k in place]) if dest else ([None] * len(place),) * 2
            where = dict(zip(place, zip(targets, there)))
            for k in work:
                it, o, r = group[k], old[k], recs[k]
                own, p = plans[k]
                r.update(date=(own or b or {}).get("local"), source=(own or {}).get("source"), plan=p, hint=it.hint,
                         writes=pk.how_written(metas[k]) if p["action"] == "write" else None)
                if k in where:
                    r["target"] = where[k][0]
                    if where[k][1]:
                        continue  # the very same file is there, not from us: leave it alone
                    r["status"] = "move" if o else "copy"
                if not journal:
                    continue
                try:
                    if k in where:
                        make_dirs(folder, journal)
                        op = {"op": "copy", "src": os.path.abspath(it.z.filename), "member": it.info.filename}
                        if o:
                            op = {"op": "move", "src": o["dst"]}
                        # written first, so a run that is killed here can be undone and continued
                        journal.add(dict(op, dst=r["target"], size=it.key[1], crc=it.key[0], dated=bool(b)))
                        os.replace(o["dst"] if o else tmps.pop(k), r["target"])
                    if p["action"]:
                        meta = dict(metas[k], path=r["target"])
                        fix_dates.apply_plan(p, meta, zone, journal, True)
                except (OSError, pk.Fail) as ex:
                    r.update(status="failed", error=str(ex))
        finally:
            for t in tmps.values():
                if os.path.exists(t):
                    os.unlink(t)
    return results


def free_space(dest):
    d = dest
    while not os.path.isdir(d):
        d = os.path.dirname(d)
    return shutil.disk_usage(d).free


# --------------------------------------------------------------------------- report

def files(n):
    return f"{n:,} {'file' if n == 1 else 'files'}"


def report(results, stats, parts, notes, a, zone, dest, journal, need):
    out = ["## Google Takeout: " + ("done" if a.apply else "preview (nothing changed yet)") + "\n"]
    good = len(parts) - len(stats["bad_parts"])
    out.append(f"Read {good} {'zip' if good == 1 else 'zips'} directly, with no unzipping. "
               f"Times stored in UTC are turned into {zone.label}.\n")
    for p, why in stats["bad_parts"]:
        out.append(f"- **`{os.path.basename(p)}` can't be read** ({why}), usually a download that didn't finish. Download "
                   f"that part again and run the same command: it adds only what's missing.")
    out += [f"- {n}" for n in notes]
    if stats["bad_parts"] or notes:
        out.append("")
    if not results:
        out.append("No photos or videos found in " + ", ".join(f"`{os.path.basename(p)}`" for p in parts) + ".")
        return "\n".join(out)
    new = [r for r in results if r["status"] in ("copy", "move")]
    there = [r for r in results if r["status"] == "already there"]
    failed = [r for r in results if r["status"] == "failed"]
    fixed = [r for r in new if r["plan"]["action"] == "write" and not r["writes"].startswith("file time only")]
    time_only = [r for r in new if r["plan"]["action"] == "write" and r["writes"].startswith("file time only")]
    unknown = [r for r in new if not r["date"]]
    rows = [("Photos and videos " + ("copied" if a.apply else "to copy"), sum(r["status"] == "copy" for r in new)),
            ("Of these, date taken written into the file", len(fixed)),
            ("Of these, date taken goes in the file time only (the format can't hold one)", len(time_only)),
            ("Of these, no date anywhere (`Unknown date` folder)", len(unknown)),
            ("Moved out of `Unknown date`, now that their JSON is here", sum(r["status"] == "move" for r in new)),
            ("Already there from an earlier run", len(there)),
            ("Repeated copies (albums) left in the zips", stats["album_copies"]),
            ("In the Google Photos trash, left out (`--include-trash` to keep)", stats["trash"]),
            ("Could not be read", len(failed))]
    out.append("| | Files |\n|---|---|")
    out += [f"| {label} | {n:,} |" for i, (label, n) in enumerate(rows) if n or i == 0]
    out.append("")
    if stats["other"]:
        out.append("Left in the zips because they aren't photo or video types this skill knows: "
                   + ", ".join(f"{n} {pk.md_escape(e)}" for e, n in stats["other"].most_common(8)) + ".\n")
    if stats["album_copies"]:
        out.append("Albums are not recreated: each photo is kept once, in its date folder.\n")
    hints = [r for r in new if r["hint"]]
    if hints:
        out.append(f"**{files(len(hints))} may have been taken in another time zone.** Each will be dated in {zone.label}. "
                   if not a.apply else f"**{files(len(hints))} may have been taken in another time zone** than {zone.label}. ")
        out[-1] += ("If most photos are from elsewhere, use `--tz Area/City`. For one trip, fix those files afterwards with "
                    "`fix_dates.py FILES --shift +9h` (the hours between the two places).\n")
        out += [f"- {pk.md_escape(r['name'])}: {r['hint']}" for r in hints[:a.limit]]
        if len(hints) > a.limit:
            out.append(f"- ... and {len(hints) - a.limit} more")
        out.append("")
    years = collections.Counter(r["date"].year if r["date"] else UNKNOWN for r in new)
    if years:
        out.append("| Year | Files |\n|---|---|")
        out += [f"| {y} | {n:,} |" for y, n in sorted(years.items(), key=lambda kv: str(kv[0]))]
        out.append("")
        out.append("Examples:\n")
        for r in (fixed + [r for r in new if r not in fixed[:5]])[:min(a.limit, 8)]:
            to = os.path.relpath(r["target"], dest) if dest else (f"{r['date']:%Y-%m-%d %H:%M}" if r["date"] else UNKNOWN)
            out.append(f"- {pk.md_escape(r['name'])} → {pk.md_escape(to)} ({pk.SOURCE_LABELS.get(r['source'], 'no date')})")
        out.append("")
    if failed:
        out.append(f"**{files(len(failed))} failed:**\n")
        out += [f"- {pk.md_escape(r['name'])} in `{r['zip']}`: {r['error']}" for r in failed[:a.limit]]
        if len(failed) > a.limit:
            out.append(f"- ... and {len(failed) - a.limit} more")
        out.append("")
    if a.apply:
        out.append(f"The photos are in `{dest}`. The zips were not changed; keep them until you have checked the new folders.")
        if journal and journal.count:
            out.append(f"Undo journal: `{journal.path}`. Undo: `{pk.undo_command(journal.path)}`.")
    elif not new:
        out.append("Nothing to do: everything is already there." if there else "Nothing can be copied.")
    else:
        quoted = " ".join(f'"{p}"' for p in a.paths)
        out.append(f"This needs {pk.human_size(need)} of free space"
                   + (f"; `{dest}` has {pk.human_size(free_space(dest))}" if dest else "") + ".")
        out.append("Nothing was changed. " + ("Run the same command with `--apply` to copy the photos." if dest else
                   f"Pick a folder for the photos, then: `python3 scripts/takeout.py {quoted} "
                   + (f"--tz {a.tz} " if a.tz else "") + "--to ~/Pictures/Google-Photos --apply`"))
    return "\n".join(out)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("paths", nargs="+", help="a Takeout zip (its other parts are found), several zips, or their folder")
    ap.add_argument("--to", help="folder for the photos (created if needed)")
    ap.add_argument("--tz", help="time zone for UTC times: Area/City or +HH:MM (default: this computer's)")
    ap.add_argument("--pattern", default="{year}/{year}-{month}", help='folder pattern (default "{year}/{year}-{month}")')
    ap.add_argument("--no-gps", action="store_true", help="don't write Takeout GPS into the new copies")
    ap.add_argument("--include-trash", action="store_true", help="also bring over photos that were in the trash")
    ap.add_argument("--apply", action="store_true", help="copy the photos (default: preview only)")
    ap.add_argument("--limit", type=int, default=20, help="examples to list per issue (default 20)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    if a.apply and not a.to:
        raise pk.Fail("Say where the photos should go: --to FOLDER.")
    zone = pk.Zone(a.tz)
    dest = os.path.abspath(os.path.expanduser(a.to)) if a.to else None
    if dest and os.path.exists(dest) and not os.path.isdir(dest):
        raise pk.Fail(f"{dest} is a file. Pick a folder for --to.")
    parts, notes = find_parts(a.paths)
    items, _, stats = load(parts, a.include_trash)
    if len(stats["bad_parts"]) == len(parts):
        raise pk.Fail("; ".join(f"{p} can't be read ({why})" for p, why in stats["bad_parts"])
                      + ". Usually the download didn't finish: download it again.")
    done = earlier_runs(dest) if dest else {}
    need = sum(it.key[1] for it in items if it.key not in done)
    journal = None
    if a.apply and items:
        free = free_space(dest)
        if need + (50 << 20) > free:
            raise pk.Fail(f"Not enough free space: the photos need {pk.human_size(need)} and {dest} has "
                          f"{pk.human_size(free)}. Nothing was changed. Free some space or pick another disk for --to.")
        os.makedirs(dest, exist_ok=True)
        journal = pk.Journal(pk.default_journal_path(dest, "takeout"), "takeout.py", argv)
    results = process(items, a, zone, dest, done, journal)
    if journal:
        journal.close()
        if not journal.count:
            os.unlink(journal.path)  # nothing was done, so there is nothing to undo
    if a.json:
        pk.out_json({"applied": a.apply, "destination": dest, "time_zone": zone.label, "zips": parts, "notes": notes,
                     "bad_parts": stats["bad_parts"], "album_copies": stats["album_copies"], "trash": stats["trash"],
                     "other_files": dict(stats["other"]), "bytes_needed": need,
                     "journal": journal.path if journal and journal.count else None,
                     "files": [{k: v for k, v in r.items() if k != "plan"} for r in results]})
    else:
        print(report(results, stats, parts, notes, a, zone, dest, journal, need))
    return 1 if results and all(r["status"] == "failed" for r in results) else 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
