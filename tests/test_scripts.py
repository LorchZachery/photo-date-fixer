"""End-to-end runs of the scripts, the way an agent runs them."""
import datetime as dt
import glob
import os
import shutil
import tempfile
import time
import unittest

import helpers as h
from helpers import pk

TIFF = h.tiff_le("2019:07:04 18:30:15", "-06:00", "Apple", "iPhone 12", (39.7392, -104.9903), "2019:07:05 10:00:00")
OLD = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))  # "downloaded" time


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.d, *parts)

    def takeout(self):
        """A small Google Takeout folder with the usual problems."""
        y = self.p("Takeout", "Google Photos", "Photos from 2015")
        album = self.p("Takeout", "Google Photos", "Trip")
        h.jpeg(os.path.join(y, "IMG_0001.jpg"), TIFF)                     # has EXIF
        h.jpeg(os.path.join(y, "IMG_0002.jpg"))                           # no EXIF, JSON has date + GPS
        h.takeout_json(os.path.join(y, "IMG_0002.jpg.supplemental-metadata.json"), "IMG_0002.jpg", 1420113600,
                       47.6, -122.3)
        h.jpeg(os.path.join(y, "IMG-20150704-WA0001.jpg"))                # WhatsApp, JSON has upload date
        h.takeout_json(os.path.join(y, "IMG-20150704-WA0001.jpg.json"), "IMG-20150704-WA0001.jpg", 1700000000)
        h.png(os.path.join(y, "Screenshot_20150801-101112.png"))          # name only
        h.mp4(os.path.join(y, "VID_0003.mp4"), 0)                         # video, JSON only
        h.takeout_json(os.path.join(y, "VID_0003.mp4.json"), "VID_0003.mp4", 1433000000)
        h.jpeg(os.path.join(y, "mystery.jpg"))                            # nothing at all
        os.makedirs(album, exist_ok=True)
        shutil.copy(os.path.join(y, "IMG_0001.jpg"), os.path.join(album, "IMG_0001.jpg"))
        for f in glob.glob(self.p("Takeout", "**", "*"), recursive=True):
            if os.path.isfile(f):
                os.utime(f, (OLD, OLD))
        return self.p("Takeout")


class Scan(Base):
    def test_report(self):
        root = self.takeout()
        code, out, err = h.run("scan.py", root, "--tz", "UTC")
        self.assertEqual(code, 0, err)
        self.assertIn("Scanned **7** files", out)
        self.assertIn("no date taken stored inside the file", out)
        self.assertIn("1 file has no date anywhere", out)
        self.assertIn("fix_dates.py", out)

    def test_json(self):
        s = h.run_json("scan.py", self.takeout(), "--tz", "UTC", "--files")
        self.assertEqual(s["files"], 7)
        self.assertEqual(len(s["no_date"]), 1)
        self.assertEqual(s["takeout_matched"], 3)
        self.assertEqual(len(s["file_list"]), 7)

    def test_missing_path_is_exit_1(self):
        code, out, err = h.run("scan.py", self.p("nope"))
        self.assertEqual(code, 1)
        self.assertIn("Not found", err)


class FixDates(Base):
    def test_preview_changes_nothing(self):
        root = self.takeout()
        before = h.tree_bytes(root)
        code, out, err = h.run("fix_dates.py", root, "--tz", "UTC")
        self.assertEqual(code, 0, err)
        self.assertIn("preview", out)
        self.assertEqual(h.tree_bytes(root), before)
        self.assertFalse(os.path.exists(os.path.join(root, ".photo-date-fixer")))

    def test_apply_writes_reads_back_and_undo_restores_every_byte(self):
        root = self.takeout()
        y = os.path.join(root, "Google Photos", "Photos from 2015")
        before = h.tree_bytes(root)
        r = h.run_json("fix_dates.py", root, "--tz", "America/Denver", "--apply")
        self.assertEqual(r["changes"], 4)
        m = pk.read_meta(os.path.join(y, "IMG_0002.jpg"))
        self.assertEqual(m["exif_DateTimeOriginal"], "2015:01:01 05:00:00")  # 12:00 UTC in Denver (MST)
        self.assertEqual(m["exif_OffsetTimeOriginal"], "-07:00")
        self.assertEqual(m["gps"], (47.6, -122.3))
        self.assertEqual(os.path.getmtime(os.path.join(y, "IMG_0002.jpg")), 1420113600)
        wa = pk.read_meta(os.path.join(y, "IMG-20150704-WA0001.jpg"))
        self.assertEqual(wa["exif_DateTimeOriginal"], "2015:07:04 00:00:00")
        self.assertNotIn("gps", wa)
        png = pk.read_meta(os.path.join(y, "Screenshot_20150801-101112.png"))
        self.assertEqual(png["exif_DateTimeOriginal"], "2015:08:01 10:11:12")
        self.assertTrue(h.png_crcs_ok(os.path.join(y, "Screenshot_20150801-101112.png")))
        vid = pk.read_meta(os.path.join(y, "VID_0003.mp4"))
        self.assertEqual(vid["mvhd_utc"], dt.datetime(2015, 5, 30, 15, 33, 20, tzinfo=dt.timezone.utc))
        # untouched: already had EXIF, and the file with no date at all
        self.assertEqual(h.tree_bytes(root)["Google Photos/Photos from 2015/IMG_0001.jpg"],
                         before["Google Photos/Photos from 2015/IMG_0001.jpg"])
        self.assertEqual(h.tree_bytes(root)["Google Photos/Photos from 2015/mystery.jpg"],
                         before["Google Photos/Photos from 2015/mystery.jpg"])
        # running again finds nothing left to do
        self.assertEqual(h.run_json("fix_dates.py", root, "--tz", "America/Denver")["changes"], 0)
        u = h.run_json("undo.py", r["journal"], "--apply")
        self.assertFalse(any(s["skipped"] for s in u["steps"]))
        self.assertEqual(h.tree_bytes(root), before)

    def test_shift_every_format_in_place(self):
        files = {"a.jpg": h.jpeg, "a.heic": h.heic, "a.png": h.png, "a.webp": h.webp}
        for name, fn in files.items():
            fn(self.p(name), TIFF)
        qt = int((dt.datetime(2019, 7, 5, 0, 30, 15, tzinfo=dt.timezone.utc) - pk.QT_EPOCH).total_seconds())
        h.mp4(self.p("a.mov"), qt, "2019-07-04T18:30:15-0600")
        before = h.tree_bytes(self.d)
        sizes = {f: os.path.getsize(self.p(f)) for f in before}
        r = h.run_json("fix_dates.py", self.d, "--shift", "+1d2h", "--apply")
        self.assertEqual(r["changes"], 5)
        for name in files:
            m = pk.read_meta(self.p(name))
            self.assertEqual(m["exif_DateTimeOriginal"], "2019:07:05 20:30:15", name)
            self.assertEqual(m["exif_DateTime"], "2019:07:06 12:00:00", name)  # each field moves from its own value
            self.assertEqual(os.path.getsize(self.p(name)), sizes[name], "shift must not change the size")
        self.assertTrue(h.png_crcs_ok(self.p("a.png")))
        mov = pk.read_meta(self.p("a.mov"))
        self.assertEqual(mov["qt_apple"], "2019-07-05T20:30:15-0600")
        self.assertEqual(mov["mvhd_utc"], dt.datetime(2019, 7, 6, 2, 30, 15, tzinfo=dt.timezone.utc))
        h.run_json("undo.py", r["journal"], "--apply")
        self.assertEqual(h.tree_bytes(self.d), before)

    def test_set_date_for_scans(self):
        h.jpeg(self.p("scan1.jpg"))
        h.jpeg(self.p("scan2.jpg"), h.tiff_le(None, make="Epson", exif_ifd=True))
        r = h.run_json("fix_dates.py", self.d, "--set", "1987-12-25 10:00", "--tz", "UTC", "--apply")
        self.assertEqual(pk.read_meta(self.p("scan1.jpg"))["exif_DateTimeOriginal"], "1987:12:25 10:00:00")
        # EXIF without a date-taken field: file time only, and the report says so
        p2 = next(p for p in r["plans"] if p["path"].endswith("scan2.jpg"))
        self.assertTrue(p2["write_as"].startswith("file time only"))
        self.assertEqual(os.path.getmtime(self.p("scan2.jpg")), 567424800)

    def test_from_filename_and_overwrite(self):
        h.jpeg(self.p("IMG_20200101_101010.jpg"), h.tiff_le("2010:01:01 00:00:00"))
        r = h.run_json("fix_dates.py", self.d, "--from", "filename")
        self.assertEqual(r["changes"], 0)  # keeps the EXIF date by default
        r = h.run_json("fix_dates.py", self.d, "--from", "filename", "--overwrite", "--apply")
        self.assertEqual(pk.read_meta(self.p("IMG_20200101_101010.jpg"))["exif_DateTimeOriginal"],
                         "2020:01:01 10:10:10")

    def test_file_times_only_never_touches_contents(self):
        root = self.takeout()
        before = {k: v[0] for k, v in h.tree_bytes(root).items()}
        h.run_json("fix_dates.py", root, "--file-times-only", "--tz", "UTC", "--apply")
        after = {k: v[0] for k, v in h.tree_bytes(root).items()}
        self.assertEqual(before, after)
        self.assertEqual(os.path.getmtime(os.path.join(root, "Google Photos", "Photos from 2015", "IMG_0002.jpg")),
                         1420113600)

    def test_bad_arguments(self):
        h.jpeg(self.p("a.jpg"))
        self.assertEqual(h.run("fix_dates.py", self.d, "--shift", "tomorrow")[0], 1)
        self.assertEqual(h.run("fix_dates.py", self.d, "--set", "last summer")[0], 1)
        self.assertEqual(h.run("fix_dates.py", self.d, "--tz", "Nowhere/Land")[0], 1)
        self.assertEqual(h.run("fix_dates.py", self.d, "--set", "2020-01-01", "--shift", "+1h")[0], 2)


class Organize(Base):
    def test_copy_with_live_photo_and_sidecar_then_rerun_and_undo(self):
        src = self.p("in")
        h.heic(os.path.join(src, "IMG_5000.HEIC"), TIFF)
        h.mp4(os.path.join(src, "IMG_5000.MOV"), 0)
        h._write(os.path.join(src, "IMG_5000.AAE"), b"<plist/>")
        h.jpeg(os.path.join(src, "IMG_20200229_235959.jpg"))
        h.jpeg(os.path.join(src, "nodate.jpg"))
        before = h.tree_bytes(src)
        dest = self.p("Library")
        r = h.run_json("organize.py", src, "--to", dest, "--rename", "{date} {time}", "--apply")
        files = sorted(os.path.relpath(f, dest) for f in glob.glob(os.path.join(dest, "**", "*"), recursive=True)
                       if os.path.isfile(f))
        self.assertEqual(files, ["2019/2019-07/2019-07-04 18-30-15.AAE", "2019/2019-07/2019-07-04 18-30-15.HEIC",
                                 "2019/2019-07/2019-07-04 18-30-15.MOV", "2020/2020-02/2020-02-29 23-59-59.jpg",
                                 "Unknown date/nodate.jpg"])
        self.assertEqual(h.tree_bytes(src), before)  # copy leaves originals alone
        again = h.run_json("organize.py", src, "--to", dest, "--rename", "{date} {time}")
        self.assertTrue(all(p["status"] == "already there" for p in again["plans"]))
        h.run_json("undo.py", r["journal"], "--apply")
        self.assertEqual([f for f in glob.glob(os.path.join(dest, "**", "*"), recursive=True) if os.path.isfile(f)], [])

    def test_name_clash_gets_suffix_never_overwrites(self):
        src = self.p("in")
        h.jpeg(os.path.join(src, "a", "IMG_20200101_101010.jpg"))
        h.jpeg(os.path.join(src, "b", "IMG_20200101_101010.jpg"))  # different random bytes
        dest = self.p("out")
        h.run_json("organize.py", src, "--to", dest, "--apply")
        got = sorted(os.listdir(os.path.join(dest, "2020", "2020-01")))
        self.assertEqual(got, ["IMG_20200101_101010-1.jpg", "IMG_20200101_101010.jpg"])

    def test_move_and_undo(self):
        src = self.p("in")
        h.jpeg(os.path.join(src, "IMG_20200101_101010.jpg"))
        before = h.tree_bytes(src)
        r = h.run_json("organize.py", src, "--to", self.p("out"), "--pattern", "{year}/{month_name}", "--move",
                       "--apply")
        self.assertTrue(os.path.exists(self.p("out", "2020", "January", "IMG_20200101_101010.jpg")))
        self.assertFalse(os.path.exists(os.path.join(src, "IMG_20200101_101010.jpg")))
        h.run_json("undo.py", r["journal"], "--apply")
        self.assertEqual(h.tree_bytes(src), before)
        self.assertFalse(os.path.exists(self.p("out", "2020")))

    def test_destination_inside_source_is_skipped(self):
        h.jpeg(self.p("IMG_20200101_101010.jpg"))
        h.run_json("organize.py", self.d, "--to", self.p("Sorted"), "--apply")
        r = h.run_json("organize.py", self.d, "--to", self.p("Sorted"))
        self.assertEqual(len(r["plans"]), 1)

    def test_same_folder_refused(self):
        h.jpeg(self.p("a.jpg"))
        self.assertEqual(h.run("organize.py", self.d, "--to", self.d)[0], 1)


class Dupes(Base):
    def test_find_keep_move_undo(self):
        root = self.takeout()
        r = h.run_json("dupes.py", root)
        self.assertEqual(len(r["groups"]), 1)
        g = r["groups"][0]
        self.assertIn("Photos from 2015", g["keep"])  # the year folder copy is kept, the album copy is extra
        self.assertIn("Trip", g["extra"][0])
        before = h.tree_bytes(root)
        moved = h.run_json("dupes.py", root, "--move-to", self.p("Dupes"), "--apply")
        self.assertTrue(os.path.exists(self.p("Dupes", "Google Photos", "Trip", "IMG_0001.jpg")))
        self.assertEqual(len(h.tree_bytes(root)), len(before) - 1)
        h.run_json("undo.py", moved["journal"], "--apply")
        self.assertEqual(h.tree_bytes(root), before)

    def test_never_deletes(self):
        h.jpeg(self.p("x.jpg"))
        shutil.copy(self.p("x.jpg"), self.p("x copy.jpg"))
        code, out, err = h.run("dupes.py", self.d, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("never deletes", err)
        self.assertEqual(sorted(os.listdir(self.d)), ["x copy.jpg", "x.jpg"])

    def test_similar_listed_not_moved(self):
        h.jpeg(self.p("a.jpg"), TIFF)
        h.jpeg(self.p("a-small.jpg"), TIFF)  # same date and size tags, different bytes
        r = h.run_json("dupes.py", self.d, "--similar")
        self.assertEqual(r["groups"], [])
        self.assertEqual(len(r["similar"]), 1)


class Undo(Base):
    def test_lists_journals_and_skips_files_changed_since(self):
        h.jpeg(self.p("a.jpg"), TIFF)
        r = h.run_json("fix_dates.py", self.d, "--shift", "+1h", "--apply")
        code, out, _ = h.run("undo.py", self.d)
        self.assertIn("fix_dates.py", out)
        h.run_json("fix_dates.py", self.d, "--set", "2001-02-03 04:05:06", "--apply")  # user changed it again
        u = h.run_json("undo.py", r["journal"], "--apply")
        self.assertTrue(any(s["skipped"] for s in u["steps"]))
        self.assertEqual(pk.read_meta(self.p("a.jpg"))["exif_DateTimeOriginal"], "2001:02:03 04:05:06")


class TesterFindings(Base):
    """Regressions for problems a fresh agent found while using the skill."""

    def test_mtime_is_read_in_the_chosen_zone(self):
        h.jpeg(self.p("scan.jpg"))
        h.run_json("fix_dates.py", self.d, "--set", "1987-12-25 10:00", "--tz", "America/Denver", "--apply")
        s = h.run_json("scan.py", self.d, "--use-mtime", "--tz", "America/Denver", "--files")
        best = s["file_list"][0]["best"]
        self.assertEqual(best["local"], "1987-12-25T10:00:00")

    def test_new_block_from_file_name_gets_the_zone_offset(self):
        h.jpeg(self.p("IMG-20150704-WA0003.jpg"))
        h.run_json("fix_dates.py", self.d, "--tz", "America/Denver", "--apply")
        self.assertEqual(pk.read_meta(self.p("IMG-20150704-WA0003.jpg"))["exif_OffsetTimeOriginal"], "-06:00")

    def test_preview_says_gps_and_file_time(self):
        root = self.takeout()
        r = h.run_json("fix_dates.py", root, "--tz", "UTC")
        p = next(p for p in r["plans"] if p["path"].endswith("IMG_0002.jpg"))
        self.assertEqual(p["write_as"], "new EXIF block with GPS, file time")

    def test_file_times_skips_files_already_right(self):
        h.jpeg(self.p("a.jpg"), TIFF)
        first = h.run_json("fix_dates.py", self.d, "--file-times-only", "--tz", "UTC", "--apply")
        self.assertEqual(first["changes"], 1)
        self.assertEqual(h.run_json("fix_dates.py", self.d, "--file-times-only", "--tz", "UTC")["changes"], 0)

    def test_undo_lists_journals_in_subfolders(self):
        h.jpeg(self.p("x", "y", "IMG_20200101_101010.jpg"))
        h.run_json("fix_dates.py", self.p("x", "y", "IMG_20200101_101010.jpg"), "--apply")
        self.assertEqual(len(h.run_json("undo.py", self.d)["journals"]), 1)

    def test_extra_copy_takes_its_own_json(self):
        root = self.takeout()
        trip = os.path.join(root, "Google Photos", "Trip")
        h.takeout_json(os.path.join(trip, "IMG_0001.jpg.supplemental-metadata.json"), "IMG_0001.jpg", 1)
        h.run_json("dupes.py", root, "--move-to", self.p("Dupes"), "--apply")
        self.assertEqual(os.listdir(trip), [])
        self.assertEqual(sorted(os.listdir(self.p("Dupes", "Google Photos", "Trip"))),
                         ["IMG_0001.jpg", "IMG_0001.jpg.supplemental-metadata.json"])

    def test_zone_hints(self):
        h.jpeg(self.p("IMG_1.jpg"))
        h.takeout_json(self.p("IMG_1.jpg.json"), "IMG_1.jpg", 1431000000, 43.4, 11.8)  # Tuscany
        h.mp4(self.p("VID_20150612_181500.mp4"), 0)
        h.takeout_json(self.p("VID_20150612_181500.mp4.json"), "VID_20150612_181500.mp4", 1434132900)
        s = h.run_json("scan.py", self.d, "--tz", "America/Denver")
        hints = {os.path.basename(x["path"]): x["hint"] for x in s["zone_hints"]}
        self.assertIn("far from", hints["IMG_1.jpg"])
        self.assertIn("+6 h", hints["VID_20150612_181500.mp4"])


class ReviewFindings(Base):
    """Regressions for the code review on 2026-12-17."""

    def test_raw_jpeg_xmp_and_live_photo_stay_together(self):
        src = self.p("in")
        h.jpeg(os.path.join(src, "IMG_0001.JPG"), TIFF)
        with open(os.path.join(src, "IMG_0001.CR2"), "wb") as f:
            f.write(TIFF)
        h._write(os.path.join(src, "IMG_0001.xmp"), b"<x/>")
        h.jpeg(os.path.join(src, "IMG_1234.jpg"), TIFF)
        h.mp4(os.path.join(src, "IMG_1234.MOV"), 0)  # 'M' sorts before 'j'
        h._write(os.path.join(src, "IMG_1234.jpg.xmp"), b"<x/>")
        r = h.run_json("organize.py", src, "--to", self.p("out"), "--rename", "{date} {time}", "--move", "--apply")
        self.assertEqual(r["errors"], [])
        got = sorted(os.listdir(self.p("out", "2019", "2019-07")))
        self.assertEqual(got, ["2019-07-04 18-30-15-1.MOV", "2019-07-04 18-30-15-1.jpg", "2019-07-04 18-30-15-1.jpg.xmp",
                               "2019-07-04 18-30-15.CR2", "2019-07-04 18-30-15.JPG", "2019-07-04 18-30-15.xmp"])
        self.assertEqual(os.listdir(src), [])

    def test_source_inside_destination_is_refused(self):
        h.jpeg(self.p("Library", "Import", "IMG_20200101_101010.jpg"))
        code, out, err = h.run("organize.py", self.p("Library", "Import"), "--to", self.p("Library"))
        self.assertEqual(code, 1)
        self.assertIn("inside the destination", err)

    def test_video_before_1904_fails_that_file_only(self):
        h.mp4(self.p("a.mp4"), 1)
        h.jpeg(self.p("b.jpg"))
        r = h.run_json("fix_dates.py", self.d, "--set", "1899-06-01 12:00", "--tz", "UTC", "--apply")
        by = {os.path.basename(p["path"]): p for p in r["plans"]}
        self.assertIn("1904", by["a.mp4"]["error"])
        self.assertEqual(pk.read_meta(self.p("b.jpg"))["exif_DateTimeOriginal"], "1899:06:01 12:00:00")
        self.assertTrue(r["journal"])

    def test_real_name_ending_in_number_matches_its_json(self):
        h.jpeg(self.p("image (1).jpg"))
        h.takeout_json(self.p("image (1).jpg.json"), "image (1).jpg", 1600000000)
        self.assertEqual(pk.TakeoutIndex().find(self.p("image (1).jpg"))[0], self.p("image (1).jpg.json"))

    def test_same_file_named_twice_is_one_file(self):
        h.jpeg(self.p("Pics", "2021", "a.jpg"))
        r = h.run_json("dupes.py", self.p("Pics"), self.p("Pics", "2021"), os.path.join(self.d, ".", "Pics"))
        self.assertEqual(r["files"], 1)
        self.assertEqual(r["groups"], [])
        f = h.run_json("fix_dates.py", self.p("Pics"), self.p("Pics", "2021", "a.jpg"), "--set", "2001-01-01")
        self.assertEqual(f["files"], 1)

    def test_unreadable_file_is_skipped_not_fatal(self):
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("needs a non-root POSIX user")
        h.jpeg(self.p("a.jpg"))
        shutil.copy(self.p("a.jpg"), self.p("b.jpg"))
        shutil.copy(self.p("a.jpg"), self.p("c.jpg"))
        os.chmod(self.p("c.jpg"), 0)
        try:
            r = h.run_json("dupes.py", self.d)
            self.assertEqual(len(r["unreadable"]), 1)
            self.assertEqual(len(r["groups"]), 1)
        finally:
            os.chmod(self.p("c.jpg"), 0o644)

    def test_shared_json_stays_with_the_file_that_still_needs_it(self):
        y = self.p("T", "Photos from 2021")
        trip = self.p("T", "Trip")
        h.jpeg(os.path.join(y, "IMG.jpg"))
        os.makedirs(trip)
        shutil.copy(os.path.join(y, "IMG.jpg"), os.path.join(trip, "IMG.jpg"))
        h.jpeg(os.path.join(trip, "IMG-edited.jpg"))
        h.takeout_json(os.path.join(trip, "IMG.jpg.json"), "IMG.jpg", 1600000000)
        h.run_json("dupes.py", self.p("T"), "--move-to", self.p("D"), "--apply")
        self.assertEqual(sorted(os.listdir(trip)), ["IMG-edited.jpg", "IMG.jpg.json"])


class AuditFindings(Base):
    def test_scan_and_fix_dates_agree_on_where_a_date_goes(self):
        h.png(self.p("Screenshot_20150801-101112.png"), h.tiff_le(None, make="Scanner"))  # EXIF, no date field
        h.jpeg(self.p("IMG_20150801_101112.jpg"), h.tiff_le(None, make="Scanner"))
        scan = {os.path.basename(f["path"]): f["write_as"]
                for f in h.run_json("scan.py", self.d, "--files")["file_list"]}
        fix = {os.path.basename(p["path"]): p["write_as"] for p in h.run_json("fix_dates.py", self.d)["plans"]}
        self.assertTrue(scan["Screenshot_20150801-101112.png"].startswith("file time only"))
        self.assertEqual({k: v.split(",")[0] for k, v in fix.items()}, scan)

    def test_no_file_times_does_not_count_files_it_cannot_change(self):
        h.jpeg(self.p("IMG_20150801_101112.jpg"), h.tiff_le(None, make="Scanner"))
        r = h.run_json("fix_dates.py", self.d, "--no-file-times", "--apply")
        self.assertEqual(r["changes"], 0)
        self.assertIsNone(r["journal"])

    def test_raf_date_is_written_inside(self):
        j = self.p("x.jpg")
        h.jpeg(j, h.tiff_le("2019:07:04 18:30:15"))
        jpg = h.read(j)
        os.remove(j)
        raf = self.p("DSCF0001.RAF")
        hdr = b"FUJIFILMCCD-RAW 0201".ljust(84, b"\0") + h.struct.pack(">II", 100, len(jpg))
        with open(raf, "wb") as f:
            f.write(hdr.ljust(100, b"\0") + jpg + b"RAWDATA")
        r = h.run_json("fix_dates.py", raf, "--set", "2001-02-03 04:05:06", "--apply")
        self.assertEqual(r["plans"][0]["write_as"], "EXIF (in place), file time")
        self.assertEqual(pk.read_meta(raf)["exif_DateTimeOriginal"], "2001:02:03 04:05:06")
        self.assertTrue(h.read(raf).endswith(b"RAWDATA"))


class SystemZoneBefore1970(unittest.TestCase):
    """Windows can't convert dates before 1970 in the local zone; the fallback must not raise."""

    def test_fallback(self):
        class OldDate(dt.datetime):
            def astimezone(self, tz=None):
                if tz is None:
                    raise OSError(22, "Invalid argument")
                return dt.datetime.astimezone(self, tz)
        z = pk.Zone(None)
        utc = z.to_utc(OldDate(1965, 7, 4, 12, 0))
        self.assertEqual(utc.tzinfo, dt.timezone.utc)
        loc, off = z.to_local(OldDate(1965, 7, 4, 12, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(loc.year, 1965)


class Help(unittest.TestCase):
    def test_every_script_has_help(self):
        for f in sorted(os.listdir(h.SCRIPTS)):
            if f.endswith(".py") and f != "photokit.py":
                code, out, err = h.run(f, "--help")
                self.assertEqual(code, 0, f)
                self.assertIn("Examples", out, f)


if __name__ == "__main__":
    unittest.main()
