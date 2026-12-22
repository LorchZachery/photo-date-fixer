"""Shared code for the photo-date-fixer scripts. Python 3.9+ standard library only.

Reads the date a photo or video was taken from:
  - EXIF in JPEG, HEIC/HEIF/AVIF, PNG, WebP, TIFF and TIFF-based RAW (DNG, CR2, NEF, ARW, ORF, RW2, PEF, SRW), Fuji RAF
  - QuickTime / MP4 movie headers (mvhd) and Apple's com.apple.quicktime.creationdate
  - Google Takeout JSON sidecar files (photoTakenTime), with all the known file-name quirks
  - file names (IMG_20210305_123456, PXL_..., WhatsApp, Screenshot, Signal, Samsung...)
  - the file's modified time (only when asked: it is usually the copy or download date)

Writes dates by overwriting existing date fields in place (same length, any container),
by inserting a new EXIF block into JPEG files that have none, and by setting file times.
Every write is recorded in an undo journal so undo.py can put the bytes back.
"""
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time

VERSION = "1.2.0"

PHOTO_EXT = {".jpg", ".jpeg", ".jpe", ".jfif", ".heic", ".heif", ".hif", ".avif", ".png", ".webp", ".gif",
             ".tif", ".tiff", ".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2",
             ".raf", ".pef", ".srw", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".qt", ".avi", ".mkv", ".mts", ".m2ts", ".webm", ".wmv",
             ".mpg", ".mpeg"}
MEDIA_EXT = PHOTO_EXT | VIDEO_EXT
SIDECAR_EXT = {".xmp", ".aae"}
JPEG_EXT = {".jpg", ".jpeg", ".jpe", ".jfif"}
HEIF_EXT = {".heic", ".heif", ".hif", ".avif"}
TIFF_EXT = {".tif", ".tiff", ".dng", ".cr2", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2", ".pef", ".srw"}
QT_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".qt"}

EXIF_FMT = "%Y:%m:%d %H:%M:%S"
QT_EPOCH = _dt.datetime(1904, 1, 1, tzinfo=_dt.timezone.utc)
UNIX_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)
SKIP_DIRS = {".git", "__pycache__", "@eaDir", ".Trashes", ".Spotlight-V100", ".fseventsd", "$RECYCLE.BIN",
             "System Volume Information", ".thumbnails", ".photo-date-fixer"}
# Earliest plausible date taken. Camera clocks that were never set say 1970, 1980, 2000-01-01 or 1904.
MIN_YEAR = 1826


class Fail(Exception):
    """A problem to report to the user (exit code 1)."""


# --------------------------------------------------------------------------- small helpers

def media_kind(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    return None


def walk_media(paths, include_hidden=False):
    """Yield media file paths under the given files and folders, sorted, skipping system folders."""
    seen = set()

    def key(path):
        return os.path.normcase(os.path.realpath(path))

    for p in paths:
        p = os.path.expanduser(p)
        if os.path.isfile(p):
            if p.lower().endswith(".zip"):
                raise Fail(f"{p} is a zip. takeout.py reads photos straight from zips: "
                           f'python3 scripts/takeout.py "{p}"')
            if media_kind(p) and key(p) not in seen:
                seen.add(key(p))
                yield p
            continue
        if not os.path.isdir(p):
            raise Fail(f"Not found: {p}")
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and (include_hidden or not d.startswith(".")))
            for name in sorted(files):
                if name.startswith("._") or (not include_hidden and name.startswith(".")):
                    continue
                full = os.path.join(root, name)
                if media_kind(full) and key(full) not in seen:
                    seen.add(key(full))
                    yield full


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def md_escape(s):
    return str(s).replace("|", "\\|")


def plausible(dt):
    if dt is None:
        return False
    now = _dt.datetime.now() + _dt.timedelta(days=2)
    if dt.year < MIN_YEAR or dt > now:
        return False
    return True


def parse_exif_date(s):
    """'2021:03:05 12:34:56' (and common variants) -> naive datetime, or None."""
    if not s:
        return None
    s = s.strip().strip("\x00").strip()
    if not s or s.startswith("0000") or set(s) <= set(" :0"):
        return None
    m = re.match(r"(\d{4})[:\-/.](\d{1,2})[:\-/.](\d{1,2})(?:[ T](\d{1,2})[:.](\d{1,2})(?:[:.](\d{1,2}))?)?", s)
    if not m:
        return None
    y, mo, d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    try:
        return _dt.datetime(y, mo, d, h, mi, se)
    except ValueError:
        return None


def parse_offset(s):
    """'+02:00' / '-0700' / 'Z' -> minutes east of UTC, or None."""
    if not s:
        return None
    s = s.strip().strip("\x00")
    if s in ("Z", "z"):
        return 0
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", s)
    if not m:
        return None
    mins = int(m.group(2)) * 60 + int(m.group(3))
    return -mins if m.group(1) == "-" else mins


def fmt_offset(mins):
    if mins is None:
        return ""
    sign = "-" if mins < 0 else "+"
    mins = abs(mins)
    return f"{sign}{mins // 60:02d}:{mins % 60:02d}"


# --------------------------------------------------------------------------- time zones

class Zone:
    """The time zone used to turn UTC times (Takeout JSON, MP4 headers) into the local time EXIF stores.

    spec: None for this computer's zone (with daylight saving), 'Area/City', or a fixed '+02:00'.
    """

    def __init__(self, spec=None):
        self.spec = spec
        self.fixed = None
        self.tz = None
        if spec in (None, "", "local"):
            self.label = "this computer's time zone (" + time.strftime("%Z") + ")"
            return
        off = parse_offset(spec) if re.fullmatch(r"[+-]\d{2}:?\d{2}|[Zz]|UTC|utc", spec) else None
        if spec in ("UTC", "utc"):
            off = 0
        if off is not None:
            self.fixed = _dt.timezone(_dt.timedelta(minutes=off))
            self.label = "UTC" + fmt_offset(off)
            return
        try:
            from zoneinfo import ZoneInfo  # Python 3.9+
            self.tz = ZoneInfo(spec)
        except Exception:
            raise Fail(f"Unknown time zone {spec!r}. Use a name like America/Denver or Europe/Paris, "
                       f"or a fixed offset like +02:00. (On Windows, names need the tzdata package from PyPI; "
                       f"a fixed offset always works.)")
        self.label = spec

    def to_local(self, utc_dt):
        """aware UTC datetime -> (naive local datetime, offset minutes)."""
        if self.fixed is not None:
            loc = utc_dt.astimezone(self.fixed)
        elif self.tz is not None:
            loc = utc_dt.astimezone(self.tz)
        else:
            try:
                loc = utc_dt.astimezone()  # system zone, DST-aware for that instant
            except (OSError, OverflowError, ValueError):  # Windows can't look up dates before 1970
                loc = utc_dt.astimezone(_current_offset())
        off = loc.utcoffset()
        return loc.replace(tzinfo=None), int(off.total_seconds() // 60) if off is not None else None

    def offset_at(self, local_naive):
        """UTC offset in minutes of this zone at that local time."""
        return self.to_local(self.to_utc(local_naive))[1]

    def to_utc(self, local_naive, offset_mins=None):
        """naive local datetime -> aware UTC datetime. offset_mins wins when known."""
        if offset_mins is not None:
            return local_naive.replace(tzinfo=_dt.timezone(_dt.timedelta(minutes=offset_mins))).astimezone(
                _dt.timezone.utc)
        if self.fixed is not None:
            return local_naive.replace(tzinfo=self.fixed).astimezone(_dt.timezone.utc)
        if self.tz is not None:
            return local_naive.replace(tzinfo=self.tz).astimezone(_dt.timezone.utc)
        try:
            return local_naive.astimezone().astimezone(_dt.timezone.utc)  # naive -> system local
        except (OSError, OverflowError, ValueError):  # Windows can't look up dates before 1970
            return local_naive.replace(tzinfo=_current_offset()).astimezone(_dt.timezone.utc)


def _current_offset():
    """This computer's UTC offset right now (used when the OS can't say what it was on an old date)."""
    return _dt.datetime.now().astimezone().tzinfo


# --------------------------------------------------------------------------- EXIF (TIFF structure)

TAG_NAMES = {0x0132: "DateTime", 0x9003: "DateTimeOriginal", 0x9004: "DateTimeDigitized",
             0x9010: "OffsetTime", 0x9011: "OffsetTimeOriginal", 0x9012: "OffsetTimeDigitized"}
TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def parse_tiff(buf, base_abs, meta):
    """Read IFD0, the EXIF IFD and the GPS IFD from a TIFF-structured block.

    buf: bytes starting at the TIFF header. base_abs: file offset of buf[0] (None when the block is not
    stored as-is in the file, which makes it read-only). Fills meta in place.
    """
    if len(buf) < 8:
        return
    bo = buf[:2]
    if bo == b"II":
        e = "<"
    elif bo == b"MM":
        e = ">"
    else:
        return
    magic = struct.unpack(e + "H", buf[2:4])[0]
    if magic not in (42, 0x55, 0x4F52, 0x5352, 43):
        return
    if magic == 43:  # BigTIFF: not supported for writing or reading here
        return
    meta["has_exif"] = True
    meta.setdefault("exif_locs", {})
    ifd0 = struct.unpack(e + "I", buf[4:8])[0]

    def read_ifd(off, which, depth=0):
        if depth > 4 or off <= 0 or off + 2 > len(buf):
            return {}
        n = struct.unpack(e + "H", buf[off:off + 2])[0]
        if n > 1000:
            return {}
        out = {}
        for i in range(n):
            p = off + 2 + 12 * i
            if p + 12 > len(buf):
                break
            tag, typ, count = struct.unpack(e + "HHI", buf[p:p + 8])
            size = TYPE_SIZES.get(typ, 1) * count
            if size <= 4:
                voff = p + 8
            else:
                voff = struct.unpack(e + "I", buf[p + 8:p + 12])[0]
            if voff + size > len(buf) or size > 1 << 20:
                continue
            raw = buf[voff:voff + size]
            out[tag] = (typ, count, raw, voff)
        return out

    def ascii_of(entry):
        return entry[2].split(b"\x00")[0].decode("latin-1", "replace").strip()

    def num(entry):
        typ, count, raw, _ = entry
        if typ == 3 and len(raw) >= 2:
            return struct.unpack(e + "H", raw[:2])[0]
        if typ == 4 and len(raw) >= 4:
            return struct.unpack(e + "I", raw[:4])[0]
        return None

    def rationals(entry):
        typ, count, raw, _ = entry
        if typ not in (5, 10):
            return []
        vals = []
        for i in range(count):
            a, b = struct.unpack(e + ("II" if typ == 5 else "ii"), raw[8 * i:8 * i + 8])
            vals.append(a / b if b else 0.0)
        return vals

    def remember(tag, entry):
        name = TAG_NAMES[tag]
        typ, count, raw, voff = entry
        if typ == 2:
            meta["exif_" + name] = ascii_of(entry)
            if base_abs is not None:
                meta["exif_locs"][name] = (base_abs + voff, count)

    d0 = read_ifd(ifd0, "ifd0")
    if 0x010F in d0:
        meta["make"] = ascii_of(d0[0x010F])
    if 0x0110 in d0:
        meta["model"] = ascii_of(d0[0x0110])
    if 0x0132 in d0:
        remember(0x0132, d0[0x0132])
    for tag in (0x9003, 0x9004):  # some RAW files keep these in IFD0
        if tag in d0:
            remember(tag, d0[tag])
    if 0x8769 in d0:
        ex = read_ifd(num(d0[0x8769]) or 0, "exif", 1)
        for tag in (0x9003, 0x9004, 0x9010, 0x9011, 0x9012):
            if tag in ex:
                remember(tag, ex[tag])
        for tag, key in ((0xA002, "width"), (0xA003, "height")):
            if tag in ex and num(ex[tag]):
                meta[key] = num(ex[tag])
        meta["exif_ifd"] = True
    if 0x8825 in d0:
        g = read_ifd(num(d0[0x8825]) or 0, "gps", 1)
        try:
            if 2 in g and 4 in g:
                la, lo = rationals(g[2]), rationals(g[4])
                if len(la) == 3 and len(lo) == 3:
                    lat = la[0] + la[1] / 60 + la[2] / 3600
                    lon = lo[0] + lo[1] / 60 + lo[2] / 3600
                    if 1 in g and ascii_of(g[1]).upper() == "S":
                        lat = -lat
                    if 3 in g and ascii_of(g[3]).upper() == "W":
                        lon = -lon
                    if abs(lat) > 1e-6 or abs(lon) > 1e-6:
                        meta["gps"] = (round(lat, 6), round(lon, 6))
        except Exception:
            pass


# --------------------------------------------------------------------------- containers

def _read_jpeg_exif(f, meta, base=0, limit=None):
    """Find the EXIF APP1 segment in a JPEG stream starting at file offset base."""
    f.seek(base)
    if f.read(2) != b"\xff\xd8":
        return False
    meta["jpeg_ok"] = True
    pos = base + 2
    while True:
        f.seek(pos)
        hdr = f.read(4)
        if len(hdr) < 4 or hdr[0] != 0xFF:
            return False
        marker = hdr[1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker in (0xD9, 0xDA):  # EOI / start of scan: no more metadata
            return False
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            pos += 2
            continue
        seglen = struct.unpack(">H", hdr[2:4])[0]
        if marker == 0xE0 and pos == base + 2:
            meta["jpeg_app0_end"] = pos + 2 + seglen
        if marker == 0xE1:
            body = f.read(seglen - 2)
            if body[:6] == b"Exif\x00\x00":
                meta["exif_container"] = "jpeg"
                parse_tiff(body[6:], pos + 10, meta)
                return True
        pos += 2 + seglen
        if limit and pos - base > limit:
            return False


def _boxes(f, start, end):
    """Yield (type, payload_start, box_end) for ISO-BMFF boxes between start and end."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(16)
        if len(hdr) < 8:
            return
        size, typ = struct.unpack(">I4s", hdr[:8])
        hlen = 8
        if size == 1:
            if len(hdr) < 16:
                return
            size = struct.unpack(">Q", hdr[8:16])[0]
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen or pos + size > end + 8:  # tolerate a few bytes of slack at EOF
            return
        yield typ.decode("latin-1"), pos + hlen, min(pos + size, end)
        pos += size


def _read_heif_exif(f, size, meta):
    meta_box = None
    for typ, ps, pe in _boxes(f, 0, size):
        if typ == "meta":
            meta_box = (ps + 4, pe)  # full box: skip version/flags
            break
    if not meta_box:
        return False
    exif_ids, locs, idat = set(), {}, None
    for typ, ps, pe in _boxes(f, *meta_box):
        f.seek(ps)
        if typ == "iinf":
            data = f.read(pe - ps)
            ver = data[0]
            cnt_size = 2 if ver == 0 else 4
            p = 4 + cnt_size
            while p + 8 <= len(data):
                bsize, btyp = struct.unpack(">I4s", data[p:p + 8])
                if bsize < 8:
                    break
                if btyp == b"infe":
                    iv = data[p + 8]
                    q = p + 12
                    if iv >= 2:
                        if iv == 2:
                            item_id = struct.unpack(">H", data[q:q + 2])[0]
                            q += 2
                        else:
                            item_id = struct.unpack(">I", data[q:q + 4])[0]
                            q += 4
                        q += 2  # protection index
                        if data[q:q + 4] == b"Exif":
                            exif_ids.add(item_id)
                p += bsize
        elif typ == "iloc":
            data = f.read(pe - ps)
            ver = data[0]
            off_size, len_size = data[4] >> 4, data[4] & 15
            base_size, idx_size = data[5] >> 4, (data[5] & 15) if ver in (1, 2) else 0
            p = 6
            if ver < 2:
                count = struct.unpack(">H", data[p:p + 2])[0]
                p += 2
            else:
                count = struct.unpack(">I", data[p:p + 4])[0]
                p += 4

            def rd(n):
                nonlocal p
                v = int.from_bytes(data[p:p + n], "big") if n else 0
                p += n
                return v

            for _ in range(count):
                item_id = rd(2 if ver < 2 else 4)
                method = rd(2) & 15 if ver in (1, 2) else 0
                rd(2)  # data reference index
                base = rd(base_size)
                ext_count = rd(2)
                extents = []
                for _ in range(ext_count):
                    if idx_size:
                        rd(idx_size)
                    extents.append((base + rd(off_size), rd(len_size)))
                locs[item_id] = (method, extents)
        elif typ == "idat":
            idat = ps
    for item_id in sorted(exif_ids):
        if item_id not in locs:
            continue
        method, extents = locs[item_id]
        if len(extents) != 1:
            continue  # split Exif items are rare; read-only skip
        off, length = extents[0]
        if method == 1:
            if idat is None:
                continue
            off += idat
        elif method != 0:
            continue
        f.seek(off)
        data = f.read(min(length, 4 << 20))
        if len(data) < 8:
            continue
        skip = struct.unpack(">I", data[:4])[0]
        t = 4 + skip
        if data[t:t + 2] not in (b"II", b"MM"):  # some writers omit the offset field contents
            k = data.find(b"Exif\x00\x00")
            if k < 0:
                continue
            t = k + 6
        meta["exif_container"] = "heif"
        parse_tiff(data[t:], off + t, meta)
        return True
    return False


def _read_png_exif(f, size, meta):
    f.seek(8)
    pos = 8
    while pos + 12 <= size:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return False
        length, typ = struct.unpack(">I4s", hdr)
        if typ == b"IHDR":
            w, h = struct.unpack(">II", f.read(8))
            meta["width"], meta["height"] = w, h
        elif typ == b"eXIf":
            data = f.read(length)
            meta["exif_container"] = "png"
            meta["png_exif_chunk"] = (pos, length)  # the chunk CRC must be rewritten after a patch
            t = 6 if data[:6] == b"Exif\x00\x00" else 0
            parse_tiff(data[t:], pos + 8 + t, meta)
            return True
        elif typ in (b"tEXt", b"iTXt") and length < 65536:
            data = f.read(length)
            key, _, val = data.partition(b"\x00")
            if key in (b"Creation Time", b"CreationTime", b"date:create"):
                meta["png_creation_text"] = val.lstrip(b"\x00").decode("latin-1", "replace")[:64]
        elif typ == b"IEND":
            return False
        pos += 12 + length
    return False


def _read_webp_exif(f, size, meta):
    f.seek(0)
    if f.read(4) != b"RIFF":
        return False
    f.seek(12)
    pos = 12
    while pos + 8 <= size:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return False
        typ, length = hdr[:4], struct.unpack("<I", hdr[4:])[0]
        if typ == b"EXIF":
            data = f.read(length)
            t = 6 if data[:6] == b"Exif\x00\x00" else 0
            meta["exif_container"] = "webp"
            parse_tiff(data[t:], pos + 8 + t, meta)
            return True
        pos += 8 + length + (length & 1)
    return False


def _read_quicktime(f, size, meta):
    moov = None
    for typ, ps, pe in _boxes(f, 0, size):
        if typ == "moov":
            moov = (ps, pe)
            break
    if not moov:
        return False
    meta["qt_ok"] = True

    def walk_meta(ps, pe):
        # QuickTime 'meta' has no version field; ISO 'meta' does. Detect by looking for a box header.
        f.seek(ps)
        head = f.read(12)
        if len(head) >= 12 and head[4:8] not in (b"hdlr", b"keys", b"ilst"):
            ps += 4
        keys = []
        for typ, a, b in _boxes(f, ps, pe):
            f.seek(a)
            if typ == "keys":
                data = f.read(b - a)
                cnt = struct.unpack(">I", data[4:8])[0]
                p = 8
                for _ in range(cnt):
                    ksize = struct.unpack(">I", data[p:p + 4])[0]
                    keys.append(data[p + 8:p + ksize].decode("latin-1", "replace"))
                    p += ksize
            elif typ == "ilst":
                for ityp, ia, ib in _boxes(f, a, b):
                    idx = struct.unpack(">I", ityp.encode("latin-1"))[0]
                    name = keys[idx - 1] if 1 <= idx <= len(keys) else ityp
                    for dtyp, da, db in _boxes(f, ia, ib):
                        if dtyp != "data":
                            continue
                        f.seek(da)
                        raw = f.read(min(db - da, 256))
                        val_off = da + 8
                        val = raw[8:].decode("utf-8", "replace")
                        if name == "com.apple.quicktime.creationdate":
                            meta["qt_apple"] = val
                            meta["qt_apple_loc"] = (val_off, len(raw) - 8)
                        elif name in ("\xa9day", "©day"):
                            meta.setdefault("qt_day", val)
                        elif name == "com.apple.quicktime.make":
                            meta.setdefault("make", val)
                        elif name == "com.apple.quicktime.model":
                            meta.setdefault("model", val)

    for typ, ps, pe in _boxes(f, *moov):
        if typ == "mvhd":
            f.seek(ps)
            data = f.read(28)
            ver = data[0]
            if ver == 1:
                ct = struct.unpack(">Q", data[4:12])[0]
                meta["mvhd_loc"] = (ps + 4, 8)
            else:
                ct = struct.unpack(">I", data[4:8])[0]
                meta["mvhd_loc"] = (ps + 4, 4)
            meta["mvhd_raw"] = ct
            if ct:
                try:
                    meta["mvhd_utc"] = QT_EPOCH + _dt.timedelta(seconds=ct)
                except OverflowError:
                    pass
        elif typ == "meta":
            walk_meta(ps, pe)
        elif typ == "udta":
            for utyp, ua, ub in _boxes(f, ps, pe):
                if utyp == "meta":
                    walk_meta(ua, ub)
                elif utyp == "\xa9day" and ub - ua < 128:
                    f.seek(ua)
                    raw = f.read(ub - ua)
                    meta.setdefault("qt_day", raw[4:].decode("utf-8", "replace").strip("\x00"))
    return True


def read_meta(path):
    """Read everything this toolkit knows about one file's dates. Never raises for bad files."""
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            return read_meta_from(f, path, st.st_size, st.st_mtime)
    except OSError as ex:
        return {"path": path, "kind": media_kind(path), "ext": os.path.splitext(path)[1].lower(),
                "errors": [f"could not read metadata ({type(ex).__name__}: {ex})"]}


def read_meta_from(f, path, size, mtime):
    """read_meta for an open binary file (a member of a zip, for example). path is only used for its name."""
    meta = {"path": path, "kind": media_kind(path), "ext": os.path.splitext(path)[1].lower(), "errors": [],
            "size": size, "mtime": mtime}
    try:
        head = f.read(32)
        meta["format"] = sniff(head, meta["ext"])
        fmt = meta["format"]
        if fmt == "jpeg":
            _read_jpeg_exif(f, meta)
        elif fmt == "heif":
            _read_heif_exif(f, size, meta)
        elif fmt == "png":
            _read_png_exif(f, size, meta)
        elif fmt == "webp":
            _read_webp_exif(f, size, meta)
        elif fmt == "tiff":
            f.seek(0)
            data = f.read(min(size, 8 << 20))
            meta["exif_container"] = "tiff"
            parse_tiff(data, 0, meta)
        elif fmt == "raf":
            f.seek(84)
            jpg_off = struct.unpack(">I", f.read(4))[0]
            _read_jpeg_exif(f, meta, base=jpg_off, limit=1 << 20)
            meta["exif_container"] = "raf" if meta.get("has_exif") else None
        elif fmt == "quicktime":
            _read_quicktime(f, size, meta)
    except Exception as ex:  # damaged or truncated file: report, keep going
        meta["errors"].append(f"could not read metadata ({type(ex).__name__}: {ex})")
    return meta


def sniff(head, ext):
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:15] == b"FUJIFILMCCD-RAW":
        return "raf"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis",
                     b"MiHE", b"MiAF") and ext not in QT_EXT:
            return "heif"
        if brand == b"crx ":
            return "cr3"
        return "quicktime"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "quicktime"
    if head[:4] in (b"II*\x00", b"MM\x00*", b"IIRO", b"IIRS", b"IIU\x00"):
        return "tiff"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "matroska"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:2] == b"BM":
        return "bmp"
    return "unknown"


# --------------------------------------------------------------------------- file names

_FN_PATTERNS = [
    # 2021-03-05 12.34.56 / 2021-03-05_12-34-56 / 20210305_123456 / 20210305-123456 / IMG_20210305_123456789
    re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
               r"(?:[ _T\-]+(?:at[ _])?([01]\d|2[0-3])[-_.:h]?([0-5]\d)[-_.:m]?([0-5]\d)?(?:\d{1,3})?)?(?!\d)"),
]
# Mac screenshots: "Screenshot 2024-05-06 at 7.08.09 PM.png" (the space before PM is often a narrow no-break space)
_FN_AMPM = re.compile(r"((?:19|20)\d{2})-(\d{2})-(\d{2}) at (\d{1,2})[.:](\d{2})[.:](\d{2})\s*([AP])M", re.I)
_WHATSAPP = re.compile(r"(?:IMG|VID|AUD|PTT|STK|DOC)-((?:19|20)\d{2})(\d{2})(\d{2})-WA\d+", re.I)


def date_from_filename(name):
    """(naive datetime, has_time) or (None, False). Recognizes the common camera, phone and app patterns."""
    base = os.path.basename(name)
    m = _WHATSAPP.search(base)
    if m:
        try:
            return _dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))), False
        except ValueError:
            return None, False
    m = _FN_AMPM.search(base)
    if m and 1 <= int(m.group(4)) <= 12:
        try:
            return _dt.datetime(*(int(x) for x in m.groups()[:3]), int(m.group(4)) % 12 + (12 if m.group(7) in "pP" else 0),
                                int(m.group(5)), int(m.group(6))), True
        except ValueError:
            return None, False
    for pat in _FN_PATTERNS:
        for m in pat.finditer(base):
            y, mo, d, h, mi, s = m.groups()
            try:
                if h is not None and mi is not None:
                    return _dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0)), True
                return _dt.datetime(int(y), int(mo), int(d)), False
            except ValueError:
                continue
    return None, False


# --------------------------------------------------------------------------- Google Takeout sidecars

_EDITED = re.compile(r"-(edited|bearbeitet|modifié|modifie|editado|modificato|bewerkt|redigerad|muokattu|"
                     r"redigeret|edytowane|upraveno|szerkesztett|編集済み|已编辑|편집됨)$", re.I)
_DUP_NAME = re.compile(r"^(.*)\((\d+)\)(\.[^.]+)?$")
_JSON_DUP = re.compile(r"^(.*?)(?:\((\d+)\))?\.json$", re.I)
TAKEOUT_JSON_SUFFIX = ".supplemental-metadata"


class TakeoutIndex:
    """Finds the Google Takeout JSON sidecar for a photo or video.

    Handles: name.jpg.json; name.jpg.supplemental-metadata.json and its truncated forms
    (name.jpg.supplemental-metad.json, name.jpg.suppl.json...); names cut at 46/51 characters;
    duplicates where '(1)' moves (IMG(1).jpg -> IMG.jpg(1).json or
    IMG.jpg.supplemental-metadata(1).json); '-edited' copies (and translated suffixes) that share the
    original's JSON; Live Photo / Motion Photo videos (IMG.MP4 uses IMG.HEIC.json); and, last, the
    'title' field inside each JSON.
    """

    def __init__(self):
        self._dirs = {}

    @staticmethod
    def _names(d):
        try:
            return os.listdir(d)
        except OSError:
            return []

    @staticmethod
    def _load(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def _load_dir(self, d):
        if d in self._dirs:
            return self._dirs[d]
        entries = []
        for name in self._names(d):
            if not name.lower().endswith(".json") or name.startswith("."):
                continue
            m = _JSON_DUP.match(name)
            stem, dup = m.group(1), int(m.group(2)) if m.group(2) else 0
            # strip the (possibly truncated) ".supplemental-metadata" part
            low = stem.lower()
            k = low.rfind(".")
            if k > 0 and len(low) - k > 1 and TAKEOUT_JSON_SUFFIX.startswith(low[k:]):
                stem = stem[:k]
            entries.append({"name": name, "stem": stem, "dup": dup, "path": os.path.join(d, name), "data": None})
        self._dirs[d] = entries
        return entries

    def _data(self, entry):
        if entry["data"] is None:
            try:
                entry["data"] = self._load(entry["path"])
            except Exception:
                entry["data"] = {}
        return entry["data"]

    def has_json(self, d):
        return bool(self._load_dir(d))

    def find(self, path):
        """-> (json_path, data, how) or (None, None, None)."""
        found = self._find(path, strip_dup=True)
        if found[0] is None and _DUP_NAME.match(os.path.basename(path)):
            found = self._find(path, strip_dup=False)  # a real name like "image (1).jpg"
        return found

    def _find(self, path, strip_dup):
        d, name = os.path.split(path)
        entries = self._load_dir(d)
        if not entries:
            return None, None, None
        stem, ext = os.path.splitext(name)
        dup = 0
        m = _DUP_NAME.match(name)
        if m and m.group(3) and strip_dup:
            stem, dup, ext = m.group(1), int(m.group(2)), m.group(3)
        edited = False
        e = _EDITED.search(stem)
        if e:
            stem = stem[:e.start()]
            edited = True
        original = stem + ext
        kind = media_kind(name)
        for entry in entries:
            if entry["dup"] != dup:
                continue
            s = entry["stem"]
            if s == original or (len(original) > len(s) >= 40 and original.startswith(s)):
                return entry["path"], self._data(entry), "edited copy" if edited else "file name"
        lower_original = original.lower()
        for entry in entries:
            if entry["dup"] == dup and entry["stem"].lower() == lower_original:
                return entry["path"], self._data(entry), "file name (case differs)"
        # Live Photo / Motion Photo video (IMG.MP4 -> IMG.HEIC.json), or .jpeg vs .jpg
        for entry in entries:
            s = entry["stem"]
            s_stem, s_ext = os.path.splitext(s)
            if entry["dup"] == dup and s_stem == stem and media_kind(s) and s_ext.lower() != ext.lower():
                if kind == "video" and media_kind(s) == "photo":
                    return entry["path"], self._data(entry), "Live/Motion Photo pair"
                if kind == media_kind(s):
                    return entry["path"], self._data(entry), "same name, other extension"
        # the title field (slow path: read every JSON in the folder once)
        for entry in entries:
            data = self._data(entry)
            title = data.get("title") if isinstance(data, dict) else None
            if title and title.lower() == lower_original and entry["dup"] == dup:
                return entry["path"], data, "JSON title"
        for entry in entries:
            data = self._data(entry)
            title = data.get("title") if isinstance(data, dict) else None
            if title and os.path.splitext(title)[0] == stem and entry["dup"] == dup:
                return entry["path"], data, "JSON title (other extension)"
        return None, None, None


def takeout_times(data):
    """-> (taken_utc aware datetime or None, (lat, lon) or None) from a Takeout JSON."""
    if not isinstance(data, dict):
        return None, None
    taken = None
    for key in ("photoTakenTime", "creationTime"):
        v = data.get(key)
        if isinstance(v, dict) and str(v.get("timestamp", "")).lstrip("-").isdigit():
            ts = int(v["timestamp"])
            if ts != 0:  # 0 means "unknown"; negative is a real date before 1970 (scanned prints)
                taken = UNIX_EPOCH + _dt.timedelta(seconds=ts)
                if key == "photoTakenTime":
                    break
                taken = None  # creationTime is the upload time, not the date taken
    gps = None
    for key in ("geoDataExif", "geoData"):
        g = data.get(key)
        if isinstance(g, dict):
            lat, lon = g.get("latitude"), g.get("longitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (abs(lat) > 1e-6 or abs(lon) > 1e-6):
                gps = (float(lat), float(lon))
                break
    return taken, gps


# --------------------------------------------------------------------------- choosing a date

SOURCE_LABELS = {
    "exif": "EXIF date taken",
    "quicktime-apple": "video creation date (Apple)",
    "quicktime": "video header (UTC)",
    "takeout": "Google Takeout JSON",
    "filename": "file name",
    "exif-modify": "EXIF modify date",
    "png-text": "PNG creation text",
    "mtime": "file modified time",
}


def candidates(meta, zone, takeout=None, use_mtime=False):
    """All date sources for one file as a list of dicts {source, local, offset, note}, best first."""
    out = []
    off = parse_offset(meta.get("exif_OffsetTimeOriginal") or meta.get("exif_OffsetTime"))
    dto = parse_exif_date(meta.get("exif_DateTimeOriginal")) or parse_exif_date(meta.get("exif_DateTimeDigitized"))
    if plausible(dto):
        out.append({"source": "exif", "local": dto, "offset": off})
    if meta.get("qt_apple"):
        m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})([+-]\d{2}:?\d{2}|Z)?", meta["qt_apple"])
        if m:
            loc = _dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
            if plausible(loc):
                out.append({"source": "quicktime-apple", "local": loc, "offset": parse_offset(m.group(2))})
    if meta.get("mvhd_utc") and meta["mvhd_utc"].year >= 1971:
        loc, o = zone.to_local(meta["mvhd_utc"])
        if plausible(loc):
            out.append({"source": "quicktime", "local": loc, "offset": o,
                        "note": "stored as UTC; shown in " + zone.label})
    if takeout:
        taken, _gps = takeout_times(takeout[1])
        if taken:
            loc, o = zone.to_local(taken)
            if plausible(loc):
                out.append({"source": "takeout", "local": loc, "offset": o,
                            "note": "stored as UTC; shown in " + zone.label})
    fn, has_time = date_from_filename(meta["path"])
    if plausible(fn):
        out.append({"source": "filename", "local": fn, "offset": None,
                    "note": None if has_time else "date only (no time in the name)", "date_only": not has_time})
    mod = parse_exif_date(meta.get("exif_DateTime"))
    if plausible(mod):
        out.append({"source": "exif-modify", "local": mod, "offset": off})
    if meta.get("png_creation_text"):
        p = parse_exif_date(meta["png_creation_text"])
        if plausible(p):
            out.append({"source": "png-text", "local": p, "offset": None})
    if use_mtime and meta.get("mtime"):
        loc, o = zone.to_local(_dt.datetime.fromtimestamp(meta["mtime"], _dt.timezone.utc))
        out.append({"source": "mtime", "local": loc, "offset": o,
                    "note": "usually the copy or download date, not the date taken"})
    return out


def best(cands):
    """Pick the date to trust. A WhatsApp-style name with only a date beats a Takeout time more than
    a day away from it (Google often uses the upload time for photos with no EXIF)."""
    if not cands:
        return None
    first = cands[0]
    if first["source"] == "takeout":
        fn = next((c for c in cands if c["source"] == "filename"), None)
        if fn and abs((fn["local"].date() - first["local"].date()).days) > 1:
            pick = dict(fn)
            pick["note"] = "file name date used: the Takeout time is %s, likely the upload date" % (
                first["local"].strftime("%Y-%m-%d"))
            return pick
    return first


def conflicts(cands, days=1):
    """Sources (excluding modify/mtime) that disagree with the best one by more than `days`."""
    b = best(cands)
    if not b:
        return []
    out = []
    for c in cands:
        if c["source"] in ("exif-modify", "mtime") or c is b or c["source"] == b["source"]:
            continue
        if abs((c["local"] - b["local"]).total_seconds()) > days * 86400:
            out.append(c)
    return out


# --------------------------------------------------------------------------- writing + journal

class Journal:
    """Undo journal: one JSON object per line, flushed after every change, so even an interrupted run
    can be undone. Ops: patch (offset, old/new hex), insert (offset, hex), times, copy, move, mkdir."""

    def __init__(self, path, tool, argv):
        self.path = path
        self.count = 0
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")
        self.add({"op": "start", "tool": tool, "version": VERSION, "argv": argv,
                  "time": _dt.datetime.now().isoformat(timespec="seconds")}, count=False)

    def add(self, op, count=True):
        self._fh.write(json.dumps(op, ensure_ascii=False) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        if count:
            self.count += 1

    def close(self):
        self.add({"op": "end", "time": _dt.datetime.now().isoformat(timespec="seconds")}, count=False)
        self._fh.close()


def journal_time(path):
    """Sort key for journals, oldest first, also for several runs within one second (-2, -3...)."""
    stamp = os.path.basename(path).split(".jsonl")[0].split("-", 2)[-1].split("-")
    return stamp[:2], int(stamp[2]) if len(stamp) > 2 and stamp[2].isdigit() else 1


def undo_command(journal_path):
    """The exact command that undoes a run, with absolute paths so it works from any folder."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "undo.py")
    return f'python3 "{script}" "{os.path.abspath(journal_path)}" --apply'


def default_journal_path(folder, tool):
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = os.path.abspath(folder)
    path = os.path.join(folder, ".photo-date-fixer", f"undo-{tool}-{stamp}.jsonl")
    n = 2
    while os.path.exists(path) or os.path.exists(path + ".undone") or os.path.exists(path + ".partly-undone"):
        path = os.path.join(folder, ".photo-date-fixer", f"undo-{tool}-{stamp}-{n}.jsonl")
        n += 1
    return path


def patch_file(path, offset, new, journal):
    """Overwrite bytes in place (same length). Keeps the file's modified time."""
    st = os.stat(path)
    try:
        return _patch(path, offset, new, journal)
    finally:
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _patch(path, offset, new, journal):
    with open(path, "r+b") as f:
        f.seek(offset)
        old = f.read(len(new))
        if old == new:
            return False
        if len(old) != len(new):
            raise Fail(f"{path}: field at {offset} is shorter than expected; file not changed")
        journal.add({"op": "patch", "path": os.path.abspath(path), "offset": offset, "old": old.hex(),
                     "new": new.hex()})
        f.seek(offset)
        f.write(new)
    return True


def _rewrite_with(path, offset, insert=b"", remove=0):
    """Insert bytes at offset (or remove `remove` bytes there) by streaming into a temp file in the same
    folder and renaming it over the original, so a crash never leaves a half-written photo."""
    d = os.path.dirname(os.path.abspath(path))
    st = os.stat(path)
    fd, tmp = tempfile.mkstemp(prefix=".pdf-tmp-", dir=d)
    try:
        with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
            remaining = offset
            while remaining:
                chunk = src.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                out.write(chunk)
                remaining -= len(chunk)
            out.write(insert)
            if remove:
                src.seek(offset + remove)
            shutil.copyfileobj(src, out, 1 << 20)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def set_times(path, ts, journal):
    st = os.stat(path)
    if abs(st.st_mtime - ts) < 1:
        return False
    journal.add({"op": "times", "path": os.path.abspath(path), "old_atime": st.st_atime, "old_mtime": st.st_mtime,
                 "new_mtime": ts})
    os.utime(path, (st.st_atime, ts))
    return True


def exif_date_bytes(local):
    return local.strftime(EXIF_FMT).encode("ascii") + b"\x00"


def write_exif_dates(meta, local, offset_mins, journal, fields=("DateTimeOriginal", "DateTimeDigitized", "DateTime")):
    """Overwrite existing EXIF date fields in place. Returns the names of fields changed."""
    changed = []
    locs = meta.get("exif_locs") or {}
    new = exif_date_bytes(local)
    for name in fields:
        if name in locs:
            off, count = locs[name]
            if count < 20:
                continue
            value = new + b"\x00" * (count - 20)
            if patch_file(meta["path"], off, value, journal):
                changed.append(name)
    if offset_mins is not None:
        txt = fmt_offset(offset_mins).encode("ascii") + b"\x00"
        for name in ("OffsetTimeOriginal", "OffsetTimeDigitized", "OffsetTime"):
            if name in locs and locs[name][1] == 7:
                if patch_file(meta["path"], locs[name][0], txt, journal):
                    changed.append(name)
    return changed


def build_exif_app1(local, offset_mins=None, gps=None):
    """A complete EXIF APP1 segment (big-endian TIFF) with the three date fields, the offset and GPS."""
    entries0, entries_exif, entries_gps = [], [], []
    date = exif_date_bytes(local)
    entries0.append((0x0132, 2, 20, date))
    entries_exif.append((0x9000, 7, 4, b"0232"))
    entries_exif.append((0x9003, 2, 20, date))
    entries_exif.append((0x9004, 2, 20, date))
    if offset_mins is not None:
        o = fmt_offset(offset_mins).encode("ascii") + b"\x00"
        entries_exif.append((0x9010, 2, 7, o))
        entries_exif.append((0x9011, 2, 7, o))
        entries_exif.append((0x9012, 2, 7, o))
    if gps:
        lat, lon = gps

        def dms(v):
            v = abs(v)
            d = int(v)
            m = int((v - d) * 60)
            s = round(((v - d) * 60 - m) * 60 * 10000)
            return struct.pack(">IIIIII", d, 1, m, 1, s, 10000)

        entries_gps.append((0x0000, 1, 4, b"\x02\x03\x00\x00"))
        entries_gps.append((0x0001, 2, 2, (b"S" if lat < 0 else b"N") + b"\x00"))
        entries_gps.append((0x0002, 5, 3, dms(lat)))
        entries_gps.append((0x0003, 2, 2, (b"W" if lon < 0 else b"E") + b"\x00"))
        entries_gps.append((0x0004, 5, 3, dms(lon)))

    # layout: header(8) | IFD0 | ExifIFD | GPS IFD | data
    n0 = len(entries0) + 1 + (1 if entries_gps else 0)
    ifd0_off = 8
    exif_off = ifd0_off + 2 + 12 * n0 + 4
    gps_off = exif_off + 2 + 12 * len(entries_exif) + 4
    data_off = gps_off + (2 + 12 * len(entries_gps) + 4 if entries_gps else 0)
    data = bytearray()

    def ifd(entries, extra):
        nonlocal data
        allents = sorted(entries + extra, key=lambda t: t[0])
        out = bytearray(struct.pack(">H", len(allents)))
        for tag, typ, count, val in allents:
            if typ == 4 and isinstance(val, int):
                out += struct.pack(">HHII", tag, typ, count, val)
            elif len(val) <= 4:
                out += struct.pack(">HHI", tag, typ, count) + val.ljust(4, b"\x00")
            else:
                out += struct.pack(">HHII", tag, typ, count, data_off + len(data))
                data += val
                if len(data) & 1:
                    data += b"\x00"
        out += b"\x00\x00\x00\x00"
        return out

    extra0 = [(0x8769, 4, 1, exif_off)] + ([(0x8825, 4, 1, gps_off)] if entries_gps else [])
    tiff = bytearray(b"MM\x00*" + struct.pack(">I", ifd0_off))
    tiff += ifd(entries0, extra0)
    tiff += ifd(entries_exif, [])
    if entries_gps:
        tiff += ifd(entries_gps, [])
    tiff += data
    body = b"Exif\x00\x00" + bytes(tiff)
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def fix_png_crc(meta, journal):
    """Recompute the CRC of the PNG eXIf chunk after its bytes were patched."""
    import zlib
    pos, length = meta["png_exif_chunk"]
    with open(meta["path"], "rb") as f:
        f.seek(pos + 4)
        body = f.read(4 + length)
    crc = struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    patch_file(meta["path"], pos + 8 + length, crc, journal)


def insert_png_exif(meta, local, offset_mins, gps, journal):
    """Add an eXIf chunk right after IHDR in a PNG that has none."""
    import zlib
    if meta.get("format") != "png" or meta.get("has_exif"):
        return False
    tiff = build_exif_app1(local, offset_mins, gps)[10:]
    chunk = struct.pack(">I", len(tiff)) + b"eXIf" + tiff + struct.pack(">I", zlib.crc32(b"eXIf" + tiff) & 0xFFFFFFFF)
    at = 8 + 25  # signature + IHDR chunk
    journal.add({"op": "insert", "path": os.path.abspath(meta["path"]), "offset": at, "data": chunk.hex()})
    _rewrite_with(meta["path"], at, insert=chunk)
    return True


def insert_jpeg_exif(meta, local, offset_mins, gps, journal):
    """Add a new EXIF block to a JPEG that has none. Returns True when written."""
    if meta.get("format") != "jpeg" or meta.get("has_exif"):
        return False
    seg = build_exif_app1(local, offset_mins, gps)
    at = meta.get("jpeg_app0_end") or 2
    journal.add({"op": "insert", "path": os.path.abspath(meta["path"]), "offset": at, "data": seg.hex()})
    _rewrite_with(meta["path"], at, insert=seg)
    return True


def write_quicktime_dates(meta, utc, journal):
    """Overwrite the movie header creation time (UTC) and Apple's creationdate string in place."""
    changed = []
    if meta.get("mvhd_loc"):
        off, size = meta["mvhd_loc"]
        secs = int((utc - QT_EPOCH).total_seconds())
        if secs < 0 or secs >= 1 << (8 * size):
            raise Fail("a video header can't hold a date before 1904; set the file time only "
                       "(--file-times-only)")
        new = secs.to_bytes(size, "big")
        # creation_time and modification_time sit next to each other
        if patch_file(meta["path"], off, new + new, journal):
            changed.append("movie header creation time")
    if meta.get("qt_apple_loc") and meta.get("qt_apple"):
        off, length = meta["qt_apple_loc"]
        old = meta["qt_apple"]
        m = re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:?\d{2}|Z)?", old)
        if m:
            tail_fmt = m.group(1) or ""
            o = parse_offset(tail_fmt) if tail_fmt else 0
            loc = utc.astimezone(_dt.timezone(_dt.timedelta(minutes=o or 0)))
            txt = loc.strftime("%Y-%m-%dT%H:%M:%S") + tail_fmt + old[m.end():]
            new = txt.encode("utf-8")
            if len(new) == length and patch_file(meta["path"], off, new, journal):
                changed.append("Apple creation date")
    return changed


def how_written(meta):
    """Where fix_dates.py stores a new date in this file (scan.py reports the same)."""
    fmt = meta.get("format")
    locs = meta.get("exif_locs") or {}
    if fmt == "quicktime":
        return "video header" if meta.get("mvhd_loc") else "file time only"
    if "DateTimeOriginal" in locs or "DateTimeDigitized" in locs:
        return "EXIF (in place)"
    if fmt == "jpeg" and meta.get("jpeg_ok") and not meta.get("has_exif"):
        return "new EXIF block"
    if fmt == "png" and not meta.get("has_exif"):
        return "new PNG EXIF chunk"
    if meta.get("has_exif"):
        return "file time only (EXIF has no date-taken field to overwrite)"
    return "file time only (format can't hold a date)"


def sha256_file(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        n = 0
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            n += len(chunk)
            if limit and n >= limit:
                break
    return h.hexdigest()


def out_json(obj):
    def default(o):
        if isinstance(o, (_dt.datetime, _dt.date)):
            return o.isoformat()
        if isinstance(o, set):
            return sorted(o)
        return str(o)
    json.dump(obj, sys.stdout, indent=1, default=default, ensure_ascii=False)
    sys.stdout.write("\n")


def run(main):
    try:
        sys.exit(main(sys.argv[1:]) or 0)
    except Fail as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Stopped. Every change made so far is in the undo journal.", file=sys.stderr)
        sys.exit(130)
