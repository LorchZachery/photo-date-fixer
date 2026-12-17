import datetime as dt
import os
import shutil
import tempfile
import unittest

import helpers as h
from helpers import pk

def load(path):
    import json
    with open(path, encoding="utf-8") as f:
        return json.load(f)


TIFF = h.tiff_le("2019:07:04 18:30:15", "-06:00", "Apple", "iPhone 12", (39.7392, -104.9903), "2019:07:05 10:00:00")
QT_2019 = int((dt.datetime(2019, 7, 5, 0, 30, 15, tzinfo=dt.timezone.utc) - pk.QT_EPOCH).total_seconds())


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def p(self, *parts):
        return os.path.join(self.d, *parts)


class ExifReaders(Base):
    def check(self, path):
        m = pk.read_meta(path)
        self.assertEqual(m["errors"], [])
        self.assertEqual(m["exif_DateTimeOriginal"], "2019:07:04 18:30:15")
        self.assertEqual(m["exif_OffsetTimeOriginal"], "-06:00")
        self.assertEqual(m["exif_DateTime"], "2019:07:05 10:00:00")
        self.assertEqual(m["make"], "Apple")
        self.assertEqual(m["model"], "iPhone 12")
        self.assertAlmostEqual(m["gps"][0], 39.7392, places=4)
        self.assertAlmostEqual(m["gps"][1], -104.9903, places=4)
        return m

    def test_jpeg(self):
        h.jpeg(self.p("a.jpg"), TIFF)
        m = self.check(self.p("a.jpg"))
        self.assertEqual(m["exif_container"], "jpeg")

    def test_heic(self):
        h.heic(self.p("a.HEIC"), TIFF)
        self.assertEqual(self.check(self.p("a.HEIC"))["exif_container"], "heif")

    def test_png(self):
        h.png(self.p("a.png"), TIFF)
        self.check(self.p("a.png"))

    def test_webp(self):
        h.webp(self.p("a.webp"), TIFF)
        self.check(self.p("a.webp"))

    def test_tiff_raw(self):
        with open(self.p("a.dng"), "wb") as f:
            f.write(TIFF)
        self.check(self.p("a.dng"))

    def test_mislabeled_extension_is_read_by_content(self):
        h.jpeg(self.p("really-a-jpeg.png"), TIFF)
        self.assertEqual(pk.read_meta(self.p("really-a-jpeg.png"))["format"], "jpeg")

    def test_zero_date_and_blank_date_are_ignored(self):
        h.jpeg(self.p("z.jpg"), h.tiff_le("0000:00:00 00:00:00"))
        c = pk.candidates(pk.read_meta(self.p("z.jpg")), pk.Zone("UTC"))
        self.assertEqual([x for x in c if x["source"] == "exif"], [])

    def test_damaged_files_do_not_crash(self):
        h.jpeg(self.p("ok.jpg"), TIFF)
        data = h.read(self.p("ok.jpg"))
        for i, cut in enumerate((3, 30, 60, 100)):
            with open(self.p(f"cut{i}.jpg"), "wb") as f:
                f.write(data[:cut])
            pk.read_meta(self.p(f"cut{i}.jpg"))
        with open(self.p("junk.heic"), "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypheic" + os.urandom(500))
        pk.read_meta(self.p("junk.heic"))
        with open(self.p("junk.mp4"), "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypisom" + b"\xff" * 300)
        pk.read_meta(self.p("junk.mp4"))
        with open(self.p("empty.jpg"), "wb"):
            pass
        pk.read_meta(self.p("empty.jpg"))


class VideoReaders(Base):
    def test_mvhd_v0_and_v1(self):
        for v in (0, 1):
            h.mp4(self.p(f"v{v}.mp4"), QT_2019, version=v)
            m = pk.read_meta(self.p(f"v{v}.mp4"))
            self.assertEqual(m["mvhd_utc"], dt.datetime(2019, 7, 5, 0, 30, 15, tzinfo=dt.timezone.utc))

    def test_apple_creationdate_wins_and_keeps_its_offset(self):
        h.mp4(self.p("IMG_1.MOV"), QT_2019, "2019-07-04T18:30:15-0600")
        c = pk.candidates(pk.read_meta(self.p("IMG_1.MOV")), pk.Zone("Europe/Paris"))
        self.assertEqual(c[0]["source"], "quicktime-apple")
        self.assertEqual(c[0]["local"], dt.datetime(2019, 7, 4, 18, 30, 15))
        self.assertEqual(c[0]["offset"], -360)

    def test_utc_header_is_shown_in_the_chosen_zone_with_dst(self):
        h.mp4(self.p("v.mp4"), QT_2019)
        c = pk.candidates(pk.read_meta(self.p("v.mp4")), pk.Zone("America/Denver"))
        self.assertEqual(c[0]["local"], dt.datetime(2019, 7, 4, 18, 30, 15))  # MDT, -6
        self.assertEqual(c[0]["offset"], -360)

    def test_unset_video_header_is_ignored(self):
        h.mp4(self.p("v.mp4"), 0)
        self.assertEqual(pk.candidates(pk.read_meta(self.p("v.mp4")), pk.Zone("UTC")), [])


class FileNames(unittest.TestCase):
    CASES = {
        "IMG_20210305_123456.jpg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "PXL_20210305_123456789.jpg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "VID_20210305_123456.mp4": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "20210305_123456.jpg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "IMG-20210305-WA0001.jpg": (dt.datetime(2021, 3, 5), False),
        "VID-20210305-WA0012.mp4": (dt.datetime(2021, 3, 5), False),
        "WhatsApp Image 2021-03-05 at 12.34.56.jpeg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "Screenshot 2021-03-05 at 12.34.56.png": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "Screenshot_20210305-123456.png": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "Screenshot_2021-03-05-12-34-56-123_com.app.jpg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "signal-2021-03-05-123456.jpg": (dt.datetime(2021, 3, 5, 12, 34, 56), True),
        "Photo 2021-03-05 12 34 56.jpg": (dt.datetime(2021, 3, 5), False),
        "2021-03-05.jpg": (dt.datetime(2021, 3, 5), False),
    }
    NONE = ["IMG_1234.jpg", "DSC01234.JPG", "IMG_99999999.jpg", "photo_20211345_123456.jpg", "1615000000.jpg"]

    def test_patterns(self):
        for name, want in self.CASES.items():
            with self.subTest(name=name):
                self.assertEqual(pk.date_from_filename(name), want)

    def test_no_false_dates(self):
        for name in self.NONE:
            with self.subTest(name=name):
                self.assertEqual(pk.date_from_filename(name)[0], None)


class Takeout(Base):
    def match(self, media, json_name, title=None):
        h.jpeg(self.p(media))
        h.takeout_json(self.p(json_name), title or media, 1600000000)
        found = pk.TakeoutIndex().find(self.p(media))
        self.assertEqual(found[0], self.p(json_name), f"{media} should match {json_name}")

    def test_classic(self):
        self.match("IMG_1.jpg", "IMG_1.jpg.json")

    def test_supplemental_metadata(self):
        self.match("IMG_1.jpg", "IMG_1.jpg.supplemental-metadata.json")

    def test_truncated_supplemental(self):
        self.match("IMG_20210305_123456789.jpg", "IMG_20210305_123456789.jpg.supplemental-me.json")

    def test_heavily_truncated_suffix(self):
        self.match("PXL_20220101_101010123.MP.jpg", "PXL_20220101_101010123.MP.jpg.s.json")

    def test_long_name_truncated_at_46(self):
        name = "A_very_long_file_name_exported_from_some_app_with_lots_of_text.jpg"
        self.match(name, name[:46] + ".json")

    def test_duplicate_number_moves(self):
        h.jpeg(self.p("IMG_1.jpg"))
        h.takeout_json(self.p("IMG_1.jpg.json"), "IMG_1.jpg", 1)
        self.match("IMG_1(1).jpg", "IMG_1.jpg(1).json", "IMG_1.jpg")
        self.assertEqual(pk.TakeoutIndex().find(self.p("IMG_1.jpg"))[0], self.p("IMG_1.jpg.json"))

    def test_duplicate_number_supplemental(self):
        self.match("IMG_2(2).jpg", "IMG_2.jpg.supplemental-metadata(2).json", "IMG_2.jpg")

    def test_edited_copy_uses_original_json(self):
        h.takeout_json(self.p("IMG_3.jpg.json"), "IMG_3.jpg", 1)
        for edited in ("IMG_3-edited.jpg", "IMG_3-bearbeitet.jpg", "IMG_3-modifié.jpg"):
            h.jpeg(self.p(edited))
            self.assertEqual(pk.TakeoutIndex().find(self.p(edited))[0], self.p("IMG_3.jpg.json"), edited)

    def test_live_photo_video_uses_still_json(self):
        h.takeout_json(self.p("IMG_4.HEIC.supplemental-metadata.json"), "IMG_4.HEIC", 1)
        h.mp4(self.p("IMG_4.MP4"), 0)
        self.assertEqual(pk.TakeoutIndex().find(self.p("IMG_4.MP4"))[0],
                         self.p("IMG_4.HEIC.supplemental-metadata.json"))

    def test_title_field_fallback(self):
        self.match("weird name.jpg", "something-else-entirely.json", "weird name.jpg")

    def test_no_json_means_no_match(self):
        h.jpeg(self.p("lonely.jpg"))
        h.takeout_json(self.p("other.jpg.json"), "other.jpg", 1)
        self.assertIsNone(pk.TakeoutIndex().find(self.p("lonely.jpg"))[0])

    def test_times_and_gps(self):
        h.takeout_json(self.p("x.json"), "x.jpg", 1600000000, 47.6, -122.3)
        taken, gps = pk.takeout_times(load(self.p("x.json")))
        self.assertEqual(taken, dt.datetime(2020, 9, 13, 12, 26, 40, tzinfo=dt.timezone.utc))
        self.assertEqual(gps, (47.6, -122.3))
        h.takeout_json(self.p("y.json"), "y.jpg", 1600000000)
        self.assertIsNone(pk.takeout_times(load(self.p("y.json")))[1])  # 0,0 is "no location"


class Choosing(Base):
    def test_exif_beats_takeout_and_filename(self):
        h.jpeg(self.p("IMG_20200101_000000.jpg"), h.tiff_le("2019:07:04 18:30:15"))
        h.takeout_json(self.p("IMG_20200101_000000.jpg.json"), "IMG_20200101_000000.jpg", 1600000000)
        m = pk.read_meta(self.p("IMG_20200101_000000.jpg"))
        tk = pk.TakeoutIndex().find(m["path"])
        c = pk.candidates(m, pk.Zone("UTC"), (tk[0], tk[1]))
        self.assertEqual(pk.best(c)["source"], "exif")
        self.assertEqual(len(pk.conflicts(c)), 2)

    def test_whatsapp_name_beats_takeout_upload_time(self):
        h.jpeg(self.p("IMG-20150704-WA0001.jpg"))
        h.takeout_json(self.p("IMG-20150704-WA0001.jpg.json"), "IMG-20150704-WA0001.jpg", 1700000000)
        m = pk.read_meta(self.p("IMG-20150704-WA0001.jpg"))
        tk = pk.TakeoutIndex().find(m["path"])
        b = pk.best(pk.candidates(m, pk.Zone("UTC"), (tk[0], tk[1])))
        self.assertEqual((b["source"], b["local"]), ("filename", dt.datetime(2015, 7, 4)))

    def test_takeout_kept_when_it_agrees_with_name(self):
        h.jpeg(self.p("IMG-20150704-WA0001.jpg"))
        ts = int(dt.datetime(2015, 7, 4, 15, 0, tzinfo=dt.timezone.utc).timestamp())
        h.takeout_json(self.p("IMG-20150704-WA0001.jpg.json"), "IMG-20150704-WA0001.jpg", ts)
        m = pk.read_meta(self.p("IMG-20150704-WA0001.jpg"))
        tk = pk.TakeoutIndex().find(m["path"])
        self.assertEqual(pk.best(pk.candidates(m, pk.Zone("UTC"), (tk[0], tk[1])))["source"], "takeout")

    def test_mtime_only_when_asked(self):
        h.jpeg(self.p("nothing.jpg"))
        m = pk.read_meta(self.p("nothing.jpg"))
        self.assertEqual(pk.candidates(m, pk.Zone("UTC")), [])
        self.assertEqual(pk.candidates(m, pk.Zone("UTC"), use_mtime=True)[0]["source"], "mtime")

    def test_future_and_ancient_dates_rejected(self):
        self.assertFalse(pk.plausible(dt.datetime.now() + dt.timedelta(days=30)))
        self.assertFalse(pk.plausible(dt.datetime(1800, 1, 1)))
        self.assertTrue(pk.plausible(dt.datetime(1999, 12, 31)))


class Zones(unittest.TestCase):
    def test_fixed_and_named(self):
        utc = dt.datetime(2021, 1, 15, 12, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(pk.Zone("+05:30").to_local(utc), (dt.datetime(2021, 1, 15, 17, 30), 330))
        self.assertEqual(pk.Zone("America/Denver").to_local(utc), (dt.datetime(2021, 1, 15, 5, 0), -420))
        self.assertEqual(pk.Zone("UTC").to_local(utc), (dt.datetime(2021, 1, 15, 12, 0), 0))

    def test_round_trip(self):
        z = pk.Zone("Europe/Paris")
        loc = dt.datetime(2021, 7, 1, 9, 0)
        self.assertEqual(z.to_local(z.to_utc(loc))[0], loc)

    def test_bad_zone(self):
        with self.assertRaises(pk.Fail):
            pk.Zone("Mars/Olympus")


if __name__ == "__main__":
    unittest.main()
