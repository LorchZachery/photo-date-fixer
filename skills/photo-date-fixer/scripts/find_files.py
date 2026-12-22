#!/usr/bin/env python3
"""Find photo folders and Google Photos Takeouts on this computer, newest first, so nobody has to type a path. Looks in the
folder you are in, Downloads, Desktop and Documents (their OneDrive copies too) or the folders you name.

Examples:
  python3 scripts/find_files.py                    # what was found, and the command to run next
  python3 scripts/find_files.py --newest           # print only the path of the newest one
  python3 scripts/find_files.py ~/Dropbox --json

Only file names, and the list of names inside a zip, are read. Nothing is opened, changed or uploaded.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import zipfile

# --- this skill's settings (the rest of the file is the same in every Lorch Labs skill)
KIND = 'photo folders'
NEXT = 'python3 scripts/scan.py'
GET = 'Google Photos: takeout.google.com > Google Photos only. Photos app on Mac: File > Export > Export Unmodified Originals.'
NAMES = re.compile('^takeout-.*\\.zip$', re.I)
MAYBE = None
INSIDE = re.compile('\\.(jpe?g|heic|png|mp4|mov)$', re.I)
FOLDERS = re.compile('takeout|photo|picture|dcim|camera|iphone|images|google', re.I)
ZIP_OK = False
DIR_FILES = False
MAGIC = None
# ---

PARTIAL = (".crdownload", ".part", ".download", ".partial", ".opdownload")
MAX_ROWS = 10


def default_dirs():
    home = os.path.expanduser("~")
    here = os.getcwd()
    dirs = [] if here == home or os.path.exists(os.path.join(here, "SKILL.md")) else [here]
    dirs.append("/mnt/user-data/uploads")  # files attached to a Claude.ai chat
    for base in (home, os.path.join(home, "OneDrive")):
        dirs += [os.path.join(base, d) for d in ("Downloads", "Desktop", "Documents")]
    out = []
    for d in dirs:
        if os.path.isdir(d) and os.path.realpath(d) not in [os.path.realpath(o) for o in out]:
            out.append(d)
    return out


def _zip_has(path):
    """True or False: does the zip hold a file we want? None: can't be read (damaged or half downloaded)."""
    try:
        with zipfile.ZipFile(path) as z:
            return any(INSIDE.search(n.replace("\\", "/")) for n in z.namelist())
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError, ValueError):
        return None


def _folder_has(path, limit=3000):
    """True if an unzipped download holds a file we want (4 levels deep, first 3,000 files)."""
    seen = 0
    for root, dirs, files in os.walk(path):
        if os.path.relpath(root, path).count(os.sep) >= 3:
            dirs[:] = []
        for f in files:
            seen += 1
            if INSIDE.search(os.path.relpath(os.path.join(root, f), os.path.dirname(path)).replace(os.sep, "/")):
                return True
        if seen > limit:
            return False
    return False


def scan(dirs, depth=1):
    """-> (rows newest first, folders that could not be read)."""
    rows, blocked, seen = [], [], set()

    def add(p, st, status, likely=True):
        rows.append({"path": p, "status": status, "likely": likely, "modified": st.st_mtime, "size": st.st_size})

    def look(folder, level):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            blocked.append(folder)
            return
        for e in entries:
            name, p = e.name, os.path.abspath(e.path)
            low = name.lower()
            real = os.path.realpath(p)
            if real in seen or low.startswith("~$"):
                continue
            seen.add(real)
            try:
                st, is_dir = e.stat(), e.is_dir()
            except OSError:
                continue
            if low.startswith("."):
                if low.endswith(".icloud") and NAMES.search(name[1:-7]):
                    add(os.path.join(folder, name[1:-7]), st, "still in iCloud: click it in Finder to download it")
                continue
            if is_dir and not (DIR_FILES and NAMES.search(name)):
                if low.endswith(PARTIAL):
                    if NAMES.search(name[:low.rfind(".")]) or low[:low.rfind(".")].endswith(".zip"):
                        add(p, st, "still downloading")
                elif FOLDERS and FOLDERS.search(name) and _folder_has(p):
                    add(p, st, "ready (folder)")
                elif level < depth and not low.endswith((".app", ".photoslibrary", ".bundle")):
                    look(p, level + 1)
                continue
            if low.endswith(PARTIAL):
                if NAMES.search(name[:low.rfind(".")]) or low[:low.rfind(".")].endswith(".zip"):
                    add(p, st, "still downloading")
            elif low.endswith(".zip") and INSIDE:
                has = _zip_has(p)
                if has:
                    add(p, st, "ready" if ZIP_OK else "unzip it first")
                elif has is None and NAMES.search(name):
                    add(p, st, "damaged or half-downloaded zip")
            elif NAMES.search(name):
                if MAGIC is None or is_dir or _starts_with(p, MAGIC):
                    add(p, st, "ready")
            elif MAYBE and MAYBE.search(name):
                add(p, st, "ready", likely=False)

    for d in dirs:
        d = os.path.abspath(os.path.expanduser(d))
        if not os.path.isdir(d):
            raise ValueError(f"Not a folder: {d}")
        look(d, 0)
    if any(r["likely"] for r in rows):
        rows = [r for r in rows if r["likely"]]
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows, blocked


def _starts_with(path, magic):
    try:
        with open(path, "rb") as f:
            return f.read(len(magic)) == magic
    except OSError:
        return False


def _size(n):
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, n // 1000)} KB"


def _quote(p):
    return "'" + p.replace("'", "'\\''") + "'" if re.search(r'["$`\\]', p) and os.name != "nt" else f'"{p}"'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="*", help="folders to look in (default: here, Downloads, Desktop, Documents)")
    ap.add_argument("--depth", type=int, default=1, help="how many subfolder levels to look into (default 1)")
    ap.add_argument("--newest", action="store_true", help="print only the path of the newest one that is ready")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    dirs = a.folders or default_dirs()
    try:
        rows, blocked = scan(dirs, max(0, a.depth))
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    ready = [r for r in rows if r["status"].startswith("ready")]
    if a.newest:
        if ready:
            print(ready[0]["path"])
            return 0
        print(f"No {KIND} ready in " + ", ".join(dirs) + ".", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"looked_in": dirs, "could_not_read": blocked, "found": [
            dict(r, modified=dt.datetime.fromtimestamp(r["modified"]).isoformat(timespec="minutes")) for r in rows],
            "next": f"{NEXT} {_quote(ready[0]['path'])}" if ready else None}, indent=2, ensure_ascii=False))
        return 0 if ready else 1
    looked = "Looked in " + (", ".join(f"`{d}`" for d in dirs) or "no folders: none of the usual ones exist") + "."
    if blocked:
        looked += " No permission to read " + ", ".join(f"`{b}`" for b in blocked) + ": allow it, or move the file."
    if not rows:
        print(f"No {KIND} found. {looked}\n\n{GET}\n\nIf the file is somewhere else, pass its path: `{NEXT} PATH`")
        return 1
    print(f"No file was given, so here are the {KIND} on this computer, newest first"
          + ("" if rows[0]["likely"] else " (their names don't say what they are, so check first)") + ".\n")
    print("| Changed | Status | Size | File |\n|---|---|---|---|")
    for r in rows[:MAX_ROWS]:
        when = dt.datetime.fromtimestamp(r["modified"]).strftime("%Y-%m-%d %H:%M")
        size = "" if "folder" in r["status"] else _size(r["size"])
        print(f"| {when} | {r['status']} | {size} | `{r['path']}` |")
    if len(rows) > MAX_ROWS:
        print(f"\n{len(rows) - MAX_ROWS} older ones are not shown (`--json` lists all).")
    print(f"\n{looked}")
    if ready:
        print(f"\nNext, if the newest one is right: `{NEXT} {_quote(ready[0]['path'])}`")
    return 0 if ready else 1


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
