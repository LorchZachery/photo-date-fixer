#!/usr/bin/env python3
"""Undo a fix_dates.py, organize.py or dupes.py run from its undo journal.

Every run with --apply writes a journal (.photo-date-fixer/undo-*.jsonl). This script reverses it, newest
change first: patched bytes go back, inserted EXIF blocks come out, file times are restored, copies
are removed, moved files go back and empty folders it made are removed. Before each step it checks that
the file still holds what the run wrote; if you changed the file since, that step is skipped and listed.

Pass a journal file, or a folder to list the journals in it. Without --apply it only shows the plan.

Examples:
  python3 scripts/undo.py ~/Downloads/Takeout                 # list journals
  python3 scripts/undo.py ~/Downloads/Takeout/.photo-date-fixer/undo-fix_dates-20261217-101500.jsonl
  python3 scripts/undo.py JOURNAL --apply
"""
import argparse
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photokit as pk  # noqa: E402


NEEDS = {"start": (), "end": (), "patch": ("path", "offset", "old", "new"), "insert": ("path", "offset", "data"),
         "times": ("path", "old_atime", "old_mtime"), "copy": ("src", "dst"), "move": ("src", "dst"), "mkdir": ("path",)}


def load(path):
    ops = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                op = json.loads(line)
            except ValueError:
                op = None
            if not isinstance(op, dict) or not all(k in op for k in NEEDS.get(op.get("op"), ("not a known op",))):
                op = {"op": "bad", "line": i}
            ops.append(op)
    return ops


def describe(op):
    o = op["op"]
    if o == "patch":
        return f"restore {len(op['old']) // 2} bytes in {op['path']}"
    if o == "insert":
        return f"remove the added EXIF block from {op['path']}"
    if o == "times":
        return f"restore the modified time of {op['path']}"
    if o == "copy":
        return f"delete the copy {op['dst']}"
    if o == "move":
        return f"move {op['dst']} back to {op['src']}"
    if o == "mkdir":
        return f"remove the folder {op['path']} if empty"
    return f"skip unreadable line {op.get('line')}"


def reverse(op):
    """Undo one op. Returns None on success or a reason it was skipped."""
    o = op["op"]
    if o == "patch":
        new, old = bytes.fromhex(op["new"]), bytes.fromhex(op["old"])
        if not os.path.exists(op["path"]):
            return "file no longer exists"
        st = os.stat(op["path"])
        with open(op["path"], "r+b") as f:
            f.seek(op["offset"])
            if f.read(len(new)) != new:
                return "file changed since; left as is"
            f.seek(op["offset"])
            f.write(old)
        os.utime(op["path"], ns=(st.st_atime_ns, st.st_mtime_ns))
        return None
    if o == "insert":
        data = bytes.fromhex(op["data"])
        if not os.path.exists(op["path"]):
            return "file no longer exists"
        with open(op["path"], "rb") as f:
            f.seek(op["offset"])
            if f.read(len(data)) != data:
                return "file changed since; left as is"
        pk._rewrite_with(op["path"], op["offset"], remove=len(data))
        return None
    if o == "times":
        if not os.path.exists(op["path"]):
            return "file no longer exists"
        os.utime(op["path"], (op["old_atime"], op["old_mtime"]))
        return None
    if o == "copy":
        if not os.path.exists(op["dst"]):
            return "copy already gone"
        if os.path.getsize(op["dst"]) != op.get("size", -1):
            return "copy changed since; left as is"
        if not os.path.exists(op["src"]):
            return "original is gone, so the copy was kept"
        os.remove(op["dst"])
        return None
    if o == "move":
        if not os.path.exists(op["dst"]):
            return "file is no longer where it was moved"
        if os.path.exists(op["src"]):
            return "something else now has the original name; left as is"
        os.makedirs(os.path.dirname(op["src"]), exist_ok=True)
        shutil.move(op["dst"], op["src"])
        return None
    if o == "mkdir":
        try:
            os.rmdir(op["path"])
        except OSError:
            return "folder not empty; kept"
        return None
    return "unreadable journal line"


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n", 1)[1])
    ap.add_argument("journal", help="an undo-*.jsonl journal, or a folder to list journals")
    ap.add_argument("--apply", action="store_true", help="undo the changes (default: preview only)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    a = ap.parse_args(argv)
    path = os.path.expanduser(a.journal)
    if os.path.isdir(path):
        found = []
        for dp, dn, fn in os.walk(path):
            if os.path.basename(dp) == ".photo-date-fixer":
                found += [os.path.join(dp, f) for f in fn if f.startswith("undo-") and f.endswith(".jsonl")]
        found.sort(key=lambda j: os.path.basename(j).split("-", 2)[-1])
        if a.json:
            pk.out_json({"journals": found})
            return 0
        if not found:
            print(f"No undo journals in {path}.")
            return 0
        print("## Undo journals\n")
        for j in found:
            ops = load(j)
            start = next((o for o in ops if o["op"] == "start"), {})
            n = sum(1 for o in ops if o["op"] not in ("start", "end"))
            done = any(o["op"] == "end" for o in ops)
            print(f"- `{j}`: {start.get('tool', '?')} at {start.get('time', '?')}, {n} changes"
                  + ("" if done else " (run was interrupted)"))
        return 0
    if not os.path.isfile(path):
        raise pk.Fail(f"Not found: {path}")
    ops = [o for o in load(path) if o["op"] not in ("start", "end")]
    if ops and all(o["op"] == "bad" for o in ops):
        raise pk.Fail(f"{path} is not an undo journal. Pass a folder to list the journals in it.")
    results = []
    for op in reversed(ops):
        if a.apply:
            try:
                why = reverse(op)
            except (OSError, ValueError, TypeError) as ex:
                why = f"failed: {ex}"
        else:
            why = None
        results.append({"step": describe(op), "skipped": why})
    if a.apply:
        os.rename(path, path + (".undone" if not any(r["skipped"] for r in results) else ".partly-undone"))
    if a.json:
        pk.out_json({"applied": a.apply, "journal": path, "steps": results})
        return 0
    skipped = [r for r in results if r["skipped"]]
    print("## Undo: " + ("done" if a.apply else "preview (nothing changed yet)") + "\n")
    print(f"{len(results)} changes in `{path}`" + (f", {len(skipped)} skipped." if a.apply else "."))
    print()
    for r in results[:50]:
        print(f"- {r['step']}" + (f" (skipped: {r['skipped']})" if r["skipped"] else ""))
    if len(results) > 50:
        print(f"- ... and {len(results) - 50} more")
    if not a.apply:
        print("\nRun again with `--apply` to undo.")
    return 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to cp1252, which can't print emoji
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    pk.run(main)
