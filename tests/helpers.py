"""Builders for small but structurally real test files. Written independently of photokit's own
EXIF writer (little-endian TIFF here, big-endian there), so reading is not only checked against itself."""
import json
import os
import struct
import subprocess
import sys
import zlib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SCRIPTS = os.path.join(ROOT, "skills", "photo-date-fixer", "scripts")
sys.path.insert(0, SCRIPTS)
import photokit as pk  # noqa: E402,F401


def tiff_le(dto=None, offset=None, make=None, model=None, gps=None, modify=None, exif_ifd=True):
    """Little-endian TIFF block: IFD0 (Make, Model, DateTime, ExifIFD, GPS) + Exif IFD + GPS IFD."""
    data = bytearray()
    ifd0, exif, gpsi = [], [], []

    def asc(s):
        return s.encode("ascii") + b"\x00"

    if make:
        ifd0.append((0x010F, 2, asc(make)))
    if model:
        ifd0.append((0x0110, 2, asc(model)))
    if modify:
        ifd0.append((0x0132, 2, asc(modify)))
    if dto:
        exif.append((0x9003, 2, asc(dto)))
        exif.append((0x9004, 2, asc(dto)))
    if offset:
        exif.append((0x9011, 2, asc(offset)))
    exif.append((0xA002, 4, struct.pack("<I", 4032)))
    exif.append((0xA003, 4, struct.pack("<I", 3024)))
    if gps:
        lat, lon = gps

        def dms(v):
            v = abs(v)
            d = int(v)
            m = int((v - d) * 60)
            s = ((v - d) * 60 - m) * 60
            return struct.pack("<IIIIII", d, 1, m, 1, int(round(s * 1000)), 1000)
        gpsi += [(1, 2, (b"S" if lat < 0 else b"N") + b"\x00"), (2, 5, dms(lat)),
                 (3, 2, (b"W" if lon < 0 else b"E") + b"\x00"), (4, 5, dms(lon))]
    n0 = len(ifd0) + (1 if exif_ifd else 0) + (1 if gps else 0)
    off_ifd0 = 8
    off_exif = off_ifd0 + 2 + 12 * n0 + 4
    off_gps = off_exif + 2 + 12 * len(exif) + 4
    off_data = off_gps + (2 + 12 * len(gpsi) + 4 if gps else 0)

    def block(entries, extra):
        nonlocal data
        ents = sorted(entries + extra)
        out = bytearray(struct.pack("<H", len(ents)))
        for tag, typ, val in ents:
            if isinstance(val, int):
                out += struct.pack("<HHII", tag, typ, 1, val)
            elif len(val) <= 4:
                count = len(val) // {2: 1, 4: 4, 5: 8}[typ] if typ != 2 else len(val)
                out += struct.pack("<HHI", tag, typ, count) + val.ljust(4, b"\x00")
            else:
                count = len(val) // {2: 1, 4: 4, 5: 8}[typ] if typ != 2 else len(val)
                out += struct.pack("<HHII", tag, typ, count, off_data + len(data))
                data += val
        out += b"\x00" * 4
        return out

    extra = ([(0x8769, 4, off_exif)] if exif_ifd else []) + ([(0x8825, 4, off_gps)] if gps else [])
    t = bytearray(b"II*\x00" + struct.pack("<I", off_ifd0))
    t += block(ifd0, extra)
    t += block(exif, [])
    if gps:
        t += block(gpsi, [])
    return bytes(t + data)


def jpeg(path, tiff=None, app0=True):
    out = bytearray(b"\xff\xd8")
    if app0:
        body = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        out += b"\xff\xe0" + struct.pack(">H", len(body) + 2) + body
    if tiff:
        body = b"Exif\x00\x00" + tiff
        out += b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    q = bytes(65)
    out += b"\xff\xdb" + struct.pack(">H", len(q) + 2) + q
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + struct.pack(">H", len(sos) + 2) + sos + os.urandom(200).replace(b"\xff", b"\x00") + b"\xff\xd9"
    _write(path, out)


def box(typ, payload):
    return struct.pack(">I", 8 + len(payload)) + typ + payload


def heic(path, tiff):
    exif_data = struct.pack(">I", 6) + b"Exif\x00\x00" + tiff
    ftyp = box(b"ftyp", b"heic" + b"\x00\x00\x00\x00" + b"mif1heic")
    hdlr = box(b"hdlr", b"\x00" * 8 + b"pict" + b"\x00" * 13)
    infe1 = box(b"infe", b"\x02\x00\x00\x00" + struct.pack(">HH", 1, 0) + b"hvc1" + b"\x00")
    infe2 = box(b"infe", b"\x02\x00\x00\x00" + struct.pack(">HH", 2, 0) + b"Exif" + b"\x00")
    iinf = box(b"iinf", b"\x00\x00\x00\x00" + struct.pack(">H", 2) + infe1 + infe2)
    pitm = box(b"pitm", b"\x00\x00\x00\x00" + struct.pack(">H", 1))

    def build(off_img, off_exif):
        iloc = box(b"iloc", b"\x00\x00\x00\x00" + bytes([0x44, 0x00]) + struct.pack(">H", 2)
                   + struct.pack(">HHHII", 1, 0, 1, off_img, 16)
                   + struct.pack(">HHHII", 2, 0, 1, off_exif, len(exif_data)))
        meta = box(b"meta", b"\x00\x00\x00\x00" + hdlr + pitm + iinf + iloc)
        return ftyp + meta
    head = build(0, 0)
    mdat_start = len(head) + 8
    head = build(mdat_start, mdat_start + 16)
    _write(path, head + box(b"mdat", b"\x00" * 16 + exif_data))


def mp4(path, created_utc_secs_1904=None, apple=None, version=0):
    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    ct = created_utc_secs_1904 or 0
    if version == 1:
        mvhd = box(b"mvhd", b"\x01\x00\x00\x00" + struct.pack(">QQIQ", ct, ct, 1000, 1000) + b"\x00" * 80)
    else:
        mvhd = box(b"mvhd", b"\x00\x00\x00\x00" + struct.pack(">IIII", ct, ct, 1000, 1000) + b"\x00" * 80)
    parts = mvhd
    if apple:
        key = b"com.apple.quicktime.creationdate"
        keys = box(b"keys", b"\x00\x00\x00\x00" + struct.pack(">I", 1) + struct.pack(">I", 8 + len(key)) + b"mdta" + key)
        data = box(b"data", struct.pack(">II", 1, 0) + apple.encode())
        ilst = box(b"ilst", struct.pack(">I", 8 + len(data)) + struct.pack(">I", 1) + data)
        hdlr = box(b"hdlr", b"\x00" * 8 + b"mdta" + b"\x00" * 13)
        parts += box(b"meta", hdlr + keys + ilst)
    moov = box(b"moov", parts)
    _write(path, ftyp + moov + box(b"mdat", os.urandom(64)))


def png(path, tiff=None):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"\x00\xff\x00\x00" * 1
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    if tiff:
        out += chunk(b"eXIf", tiff)
    out += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    _write(path, out)


def png_crcs_ok(path):
    with open(path, "rb") as f:
        d = f.read()
    p = 8
    while p < len(d):
        n, t = struct.unpack(">I4s", d[p:p + 8])
        if struct.unpack(">I", d[p + 8 + n:p + 12 + n])[0] != zlib.crc32(d[p + 4:p + 8 + n]) & 0xFFFFFFFF:
            return False
        p += 12 + n
    return True


def webp(path, tiff):
    exif = b"EXIF" + struct.pack("<I", len(tiff)) + tiff + (b"\x00" if len(tiff) & 1 else b"")
    vp8 = b"VP8 " + struct.pack("<I", 10) + b"\x00" * 10
    body = b"WEBP" + vp8 + exif
    _write(path, b"RIFF" + struct.pack("<I", len(body)) + body)


def takeout_json(path, title, taken_ts, lat=0.0, lon=0.0):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"title": title, "photoTakenTime": {"timestamp": str(taken_ts), "formatted": "x"},
                   "creationTime": {"timestamp": "1700000000"},
                   "geoData": {"latitude": lat, "longitude": lon, "altitude": 0.0}}, f)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def _write(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def run(script, *args):
    """Run a script as the user would. -> (exit code, stdout, stderr)."""
    p = subprocess.run([sys.executable, os.path.join(SCRIPTS, script)] + [str(a) for a in args],
                       capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def run_json(script, *args):
    code, out, err = run(script, *args, "--json")
    if code != 0:
        raise AssertionError(f"{script} exited {code}: {err}")
    return json.loads(out)


def tree_bytes(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d != ".photo-date-fixer"]
        for f in fn:
            p = os.path.join(dp, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = (fh.read(), int(os.stat(p).st_mtime))
    return out
