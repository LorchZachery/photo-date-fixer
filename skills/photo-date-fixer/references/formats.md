# File formats: what is read and what is written

The format is detected from the file's first bytes, not its extension, so a mislabeled file still works.

| Format | Date read from | `fix_dates.py` writes | Notes |
|---|---|---|---|
| JPEG (.jpg .jpeg .jfif) | EXIF | existing date fields in place; a new EXIF block if the file has no EXIF at all | Files with EXIF but no date-taken field (some scans and edited exports) get the file time only. |
| HEIC / HEIF / AVIF | EXIF item | existing date fields in place | No EXIF item: file time only. |
| PNG | eXIf chunk, `Creation Time` text | date fields in place (chunk CRC fixed); a new eXIf chunk if none | eXIf is a newer part of PNG: exiftool and many current apps read it, some viewers ignore it (the file time covers those). |
| WebP | EXIF chunk | date fields in place | No EXIF chunk: file time only. |
| TIFF, DNG, CR2, NEF, ARW, ORF, RW2, PEF, SRW | EXIF (TIFF structure) | date fields in place | |
| Fuji RAF | EXIF of the embedded JPEG | date fields in place | |
| Canon CR3 | not read | file time only | Dates come from the file name or Takeout. |
| MP4, MOV, M4V, 3GP | movie header (mvhd), Apple creation date | movie header creation and modification time (UTC); Apple creation date in place | |
| GIF, BMP, AVI, MKV, MTS, WebM, WMV, MPG | not read | file time only | |

Sidecars: `.xmp` and `.aae` files travel with their photo in `organize.py` and get the same new name. Takeout `.json` files are not copied (their date is in the photo after `fix_dates.py`).

## How writing works

- **In place, same length.** A date field is overwritten with the same number of bytes, so nothing else in the file moves: camera maker notes, thumbnails, Live Photo links and the image itself are untouched, and nothing is re-encoded.
- **New EXIF block** (JPEG/PNG with none): a small block with DateTimeOriginal, DateTimeDigitized, DateTime, the time zone offset, and GPS from Takeout when present. The file is rewritten into a temporary file in the same folder and renamed over the original, so an interruption never leaves a half-written photo.
- **File time**: the modified time is set to the date taken (converted with the time zone) on every file whose date was written, unless `--no-file-times`. `--file-times` also sets it on files that already had the right date inside, and `--file-times-only` never touches file contents.
- `--shift` moves each date field from its own value (so a later modify date stays later).

## Undo journal

Every `--apply` run writes `.photo-date-fixer/undo-<script>-<time>.jsonl` (in the scanned folder for `fix_dates.py`, in the destination for `organize.py`, in the `--move-to` folder for `dupes.py`). Each line records one change as it happens: the old and new bytes of a patch, an inserted block, the old file time, a copy, a move or a new folder. `undo.py` reverses them newest first and checks each file still holds what the run wrote; a file changed since is skipped and listed. A journal that was undone is renamed to `.undone`.

## What is never done

- Deleting a photo or video. `dupes.py` moves extra copies to a folder; `organize.py` copies unless `--move`.
- Overwriting a file at a destination. Name clashes get `-1`, `-2`...; identical files already there are skipped.
- Changing pixels, orientation, maker notes or anything other than date fields, the offset fields and (for new blocks only) GPS.
