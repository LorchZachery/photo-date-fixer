"""takeout.py: several Takeout zips in, dated folders out, without unpacking them first."""
import json
import os
import shutil
import struct
import tempfile
import unittest
import zipfile

import helpers as h

GP = "Takeout/Google Photos/"
Y15 = GP + "Photos from 2015/"
STAMP = "takeout-20260101T120000Z"
T1, T2 = 1420113600, 1433000000  # 2015-01-01 12:00 UTC, 2015-05-30 15:33:20 UTC


class Zips(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.dl = os.path.join(self.tmp, "Downloads")
        self.dest = os.path.join(self.tmp, "Pictures", "Google")
        os.makedirs(self.dl)
        self.n = 0

    def photo(self, kind="jpeg", dto=None, salt=True, **kw):
        """Bytes of a small photo, different each time."""
        self.n += 1
        p = os.path.join(self.tmp, f"src{self.n}")
        if kind == "mp4":
            h.mp4(p, 0)
        else:
            getattr(h, kind)(p, h.tiff_le(dto=dto, **kw) if dto or kw or kind == "heic" else None)
        data = h.read(p)
        os.unlink(p)
        return data + (b"" if kind in ("png", "mp4", "heic") else struct.pack(">I", self.n))

    def js(self, ts, title="x.jpg", **kw):
        return json.dumps(dict({"title": title, "photoTakenTime": {"timestamp": str(ts)},
                                "geoData": {"latitude": 47.6, "longitude": -122.3, "altitude": 0.0}}, **kw)).encode()

    def part(self, n, files, stamp=STAMP, name=None):
        p = os.path.join(self.dl, name or f"{stamp}-{n:03d}.zip")
        with zipfile.ZipFile(p, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        return p

    def go(self, *args, code=0):
        c, out, err = h.run("takeout.py", *args, "--tz", "UTC")
        self.assertEqual(c, code, err or out)
        return out if not code else err

    def js_run(self, *args):
        return json.loads(self.go(*args, "--json"))

    def got(self):
        """Files in dest, without the journal folder."""
        return sorted(os.path.relpath(os.path.join(dp, f), self.dest).replace(os.sep, "/")
                      for dp, _, fs in os.walk(self.dest) if ".photo-date-fixer" not in dp for f in fs)

    def exif(self, rel):
        return h.pk.read_meta(os.path.join(self.dest, rel)).get("exif_DateTimeOriginal")

    def journals(self):
        d = os.path.join(self.dest, ".photo-date-fixer")
        return sorted((os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl")), key=h.pk.journal_time)


class Export(Zips):
    def export(self):
        a, b, wa = self.photo(), self.photo(dto="2015:03:04 05:06:07"), self.photo()
        p1 = self.part(1, {Y15 + "IMG_0002.jpg": a, Y15 + "IMG_0001.jpg": b, GP + "Trip/IMG_0001.jpg": b,
                           GP + "Trip/metadata.json": b'{"title": "Trip"}', "Takeout/archive_browser.html": b"x"})
        self.part(2, {Y15 + "IMG_0002.jpg.supplemental-metadata.json": self.js(T1),
                      Y15 + "VID_0003.mp4": self.photo("mp4"), Y15 + "VID_0003.mp4.json": self.js(T2),
                      Y15 + "IMG-20150704-WA0001.jpg": wa, Y15 + "IMG-20150704-WA0001.jpg.json": self.js(1700000000)})
        self.part(3, {Y15 + "mystery.jpg": self.photo(), Y15 + "MOTION.MP": b"zz"})
        return p1

    def test_json_in_another_part_albums_and_undo(self):
        p1 = self.export()
        before = h.tree_bytes(self.dl)
        out = self.go(p1)
        self.assertIn("Read 3 zips directly", out)
        self.assertIn("nothing changed yet", out)
        self.assertFalse(os.path.exists(self.dest))
        self.go(p1, "--to", self.dest)
        self.assertFalse(os.path.exists(self.dest), "a preview must not create the folder")
        out = self.go(p1, "--to", self.dest, "--apply")
        self.assertEqual(self.got(), ["2015/2015-01/IMG_0002.jpg", "2015/2015-03/IMG_0001.jpg",
                                      "2015/2015-05/VID_0003.mp4", "2015/2015-07/IMG-20150704-WA0001.jpg",
                                      "Unknown date/mystery.jpg"])
        self.assertEqual(self.exif("2015/2015-01/IMG_0002.jpg"), "2015:01:01 12:00:00")
        self.assertEqual(h.tree_bytes(self.dl), before)
        self.assertIn("| Repeated copies (albums) left in the zips | 1 |", out)
        self.assertIn("1 .mp", out)
        code, out, err = h.run("undo.py", self.journals()[0], "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.got(), [], out)
        self.assertEqual(h.tree_bytes(self.dl), before)

    def test_running_again_adds_nothing(self):
        p1 = self.export()
        self.go(p1, "--to", self.dest, "--apply")
        first = h.tree_bytes(self.dest)
        out = self.go(p1, "--to", self.dest, "--apply")
        self.assertIn("| Already there from an earlier run | 5 |", out)
        self.assertEqual(h.tree_bytes(self.dest), first)

    def test_scan_and_folder_lead_here(self):
        p1 = self.export()
        for arg in (p1, self.dl):
            code, out, err = h.run("scan.py", arg, "--tz", "UTC")
            self.assertEqual(code, 0, err)
            self.assertIn("Read 3 zips directly", out)
        for script in ("fix_dates.py", "dupes.py"):
            code, out, err = h.run(script, p1)
            self.assertEqual(code, 1)
            self.assertIn("takeout.py", err)

    def test_stopped_halfway(self):
        p1 = self.export()
        self.go(p1, "--to", self.dest, "--apply")
        whole = h.tree_bytes(self.dest)
        j = self.journals()[0]
        with open(j, encoding="utf-8") as f:
            lines = f.readlines()
        copies = [i for i, ln in enumerate(lines) if '"copy"' in ln]
        gone = [json.loads(lines[i])["dst"] for i in copies[2:]]
        with open(j, "w", encoding="utf-8") as f:  # as if killed right after the second copy was written down
            f.writelines(lines[:copies[1] + 1])
        for g in gone:
            os.unlink(g)
        second = json.loads(lines[copies[1]])
        with zipfile.ZipFile(second["src"]) as z, open(second["dst"], "wb") as f:
            f.write(z.read(second["member"]))  # copied, but its date not written yet
        self.go(p1, "--to", self.dest, "--apply")
        now = h.tree_bytes(self.dest)
        photos = lambda t: {k: v for k, v in t.items() if ".photo-date-fixer" not in k}  # noqa: E731
        self.assertEqual(photos(now), photos(whole))


class Problems(Zips):
    def test_late_part_moves_photo_out_of_unknown(self):
        self.part(1, {Y15 + "a.jpg": self.photo(), Y15 + "b.jpg": self.photo()})
        p3 = self.part(3, {Y15 + "b.jpg.json": self.js(T1)})
        out = self.go(p3, "--to", self.dest, "--apply")
        self.assertIn("**Missing part**", out)
        self.assertIn("002", out)
        self.assertEqual(self.got(), ["2015/2015-01/b.jpg", "Unknown date/a.jpg"])
        self.part(2, {Y15 + "a.jpg.json": self.js(T2)})
        out = self.go(p3, "--to", self.dest, "--apply")
        self.assertEqual(self.got(), ["2015/2015-01/b.jpg", "2015/2015-05/a.jpg"])
        self.assertEqual(self.exif("2015/2015-05/a.jpg"), "2015:05:30 15:33:20")
        self.assertNotIn("Missing", out)
        for j in reversed(self.journals()):
            h.run("undo.py", j, "--apply")
        self.assertEqual(self.got(), [])

    def test_half_downloaded_part(self):
        good = self.part(1, {Y15 + "a.jpg": self.photo(), Y15 + "a.jpg.json": self.js(T1)})
        bad = self.part(2, {Y15 + "b.jpg": self.photo()})
        with open(bad, "r+b") as f:
            f.truncate(os.path.getsize(bad) - 40)
        out = self.go(good, "--to", self.dest, "--apply")
        self.assertIn(f"**`{STAMP}-002.zip` can't be read**", out)
        self.assertEqual(self.got(), ["2015/2015-01/a.jpg"])
        self.assertIn("download it again", self.go(self.lone(bad), code=1))

    def lone(self, p):
        q = os.path.join(self.tmp, "x.zip")
        shutil.copy(p, q)
        return q

    def test_damaged_photo_is_reported_and_leaves_nothing_behind(self):
        a = self.photo()
        p = self.part(1, {Y15 + "a.jpg": a, Y15 + "b.jpg": self.photo(), Y15 + "b.jpg.json": self.js(T1)})
        with open(p, "rb") as f:
            raw = bytearray(f.read())
        raw[raw.index(a) + len(a) - 1] ^= 255
        with open(p, "wb") as f:
            f.write(raw)
        out = self.go(p, "--to", self.dest, "--apply")
        self.assertIn("1 file failed", out)
        self.assertEqual(self.got(), ["2015/2015-01/b.jpg"])

    def test_encrypted(self):
        p = self.part(1, {Y15 + "a.jpg": self.photo()})
        with open(p, "rb") as f:
            raw = bytearray(f.read())
        raw[6] |= 1
        raw[raw.index(b"PK\x01\x02") + 8] |= 1
        with open(p, "wb") as f:
            f.write(raw)
        self.assertIn("encrypted", h.run("takeout.py", p, "--to", self.dest, "--apply")[1])
        self.assertEqual(self.got(), [])

    def test_same_part_twice_and_other_exports(self):
        files = {Y15 + "a.jpg": self.photo(), Y15 + "a.jpg.json": self.js(T1)}
        self.part(1, files)
        self.part(1, files, name=f"{STAMP}-001 (1).zip")
        self.part(1, {Y15 + "old.jpg": self.photo()}, stamp="takeout-20250101T120000Z")
        r = self.js_run(self.dl)
        self.assertEqual([f["name"] for f in r["files"]], ["a.jpg"])
        self.assertEqual(r["album_copies"], 0)
        self.assertIn("2 exports", r["notes"][0])

    def test_newer_part_names(self):
        self.part(1, {Y15 + "a.jpg": self.photo()}, name=f"{STAMP}-3-001.zip")
        p = self.part(2, {Y15 + "a.jpg.json": self.js(T1)}, name=f"{STAMP}-3-002.zip")
        r = self.js_run(p)
        self.assertEqual(r["notes"], [])
        self.assertTrue(r["files"][0]["date"].startswith("2015-01-01"))

    def test_trash_and_other_google_apps_stay_out(self):
        p = self.part(1, {Y15 + "a.jpg": self.photo(), Y15 + "a.jpg.json": self.js(T1, trashed=True),
                          Y15 + "b.jpg": self.photo(), Y15 + "b.jpg.json": self.js(T1),
                          "Takeout/Drive/scan.jpg": self.photo()})
        r = self.js_run(p)
        self.assertEqual([f["name"] for f in r["files"]], ["b.jpg"])
        self.assertEqual(r["trash"], 1)
        self.assertEqual(len(self.js_run(p, "--include-trash")["files"]), 2)

    def test_names_that_clash_and_live_photos(self):
        p = self.part(1, {Y15 + "IMG_1.jpg": self.photo(), Y15 + "IMG_1.jpg.json": self.js(T1),
                          GP + "Trip/IMG_1.jpg": self.photo(), GP + "Trip/IMG_1.jpg.json": self.js(T1 + 60),
                          Y15 + "LIVE.HEIC": self.photo("heic", dto="2015:01:02 03:04:05"),
                          Y15 + "LIVE.MP4": self.photo("mp4")})
        self.go(p, "--to", self.dest, "--apply")
        self.assertEqual(self.got(), ["2015/2015-01/IMG_1-1.jpg", "2015/2015-01/IMG_1.jpg",
                                      "2015/2015-01/LIVE.HEIC", "2015/2015-01/LIVE.MP4"])

    def test_big_video_is_read_inside_the_zip(self):
        src = os.path.join(self.tmp, "v.mp4")
        h.mp4(src, 1433000000 + 2082844800)
        data = h.read(src)
        n = struct.unpack(">I", data[:4])[0]  # after ftyp: 40 MB of video, then the header, as phones write it
        data = data[:n] + struct.pack(">I", 40 << 20) + b"free" + bytes((40 << 20) - 8) + data[n:]
        p = self.part(1, {Y15 + "v.mp4": data})
        f = self.js_run(p)["files"][0]
        self.assertTrue(f["date"].startswith("2015-05-30"), f)
        self.go(p, "--to", self.dest, "--apply")
        self.assertEqual(self.got(), ["2015/2015-05/v.mp4"])

    def test_never_writes_outside_or_over_a_file(self):
        os.makedirs(os.path.join(self.dest, "2015", "2015-01"))
        mine = os.path.join(self.dest, "2015", "2015-01", "evil.jpg")
        with open(mine, "wb") as f:
            f.write(b"mine")
        p = self.part(1, {"../../evil.jpg": self.photo(dto="2015:01:01 00:00:00"),
                          "/abs/CON.jpg": self.photo(dto="2015:01:01 00:00:00")}, name="photos.zip")
        self.go(p, "--to", self.dest, "--apply")
        self.assertEqual(h.read(mine), b"mine")
        self.assertIn("2015/2015-01/evil-1.jpg", self.got())
        self.assertEqual(len(self.got()), 3)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.jpg")))
        self.assertNotIn("2015/2015-01/CON.jpg", self.got())  # a reserved name on Windows

    def test_clear_errors(self):
        p = self.part(1, {Y15 + "a.jpg": self.photo()})
        self.assertIn("--to", self.go(p, "--apply", code=1))
        tgz = os.path.join(self.dl, f"{STAMP}-001.tgz")
        open(tgz, "wb").close()
        self.assertIn(".tgz", self.go(tgz, code=1))
        self.assertIn("Not found", self.go(os.path.join(self.dl, "no.zip"), code=1))
        self.assertIn("No photos or videos", self.go(self.part(9, {"a.txt": b"x"}, name="t.zip")))

    def test_not_enough_disk_space(self):
        import takeout
        p = self.part(1, {Y15 + "a.jpg": self.photo()})
        real = takeout.free_space
        takeout.free_space = lambda d: 10
        self.addCleanup(setattr, takeout, "free_space", real)
        with self.assertRaisesRegex(h.pk.Fail, "Not enough free space"):
            takeout.main([p, "--to", self.dest, "--apply"])
        self.assertFalse(os.path.exists(self.dest))


if __name__ == "__main__":
    unittest.main()
