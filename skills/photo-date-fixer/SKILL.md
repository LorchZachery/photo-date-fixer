---
name: photo-date-fixer
description: Photo date fixer and photo organizer that reads and fixes the date taken of photos and videos with tested scripts. Use when photos show the wrong date or sort in the wrong order, for a Google Takeout photos metadata fixer (restore Google Takeout photos dates from the zip and JSON files, supplemental-metadata.json), when moving from Google Photos to iCloud, a Mac or a hard drive, when WhatsApp, Signal or Messenger photos have the wrong date, to edit photo date and time or change the date taken on photos in batch, shift dates because the camera clock or time zone was wrong, set a date on scanned prints, organize photos by date taken into folders by year and month, sort photos by date taken on iPhone, Mac, Windows or Android, rename photos by date taken, find duplicate photos and videos, or see which files have no date. Reads EXIF from JPEG, HEIC, PNG, WebP, TIFF and RAW, MP4 and MOV headers, Takeout JSON and file names. Previews first, never re-encodes, never deletes, and every change can be undone.
license: MIT
compatibility: Python 3.9+ standard library only. Works offline on macOS, Windows and Linux. Time zone names on Windows need the tzdata package; a fixed offset like +02:00 always works.
metadata:
  author: Lorch Labs LLC
  version: "1.2.0"
---

# Photo Date Fixer

Fix the "date taken" of photos and videos, sort them into dated folders and find duplicates, with scripts that read the files themselves. A chatbot can't see a file's metadata: **never guess dates or tell the user what a file contains without running the scripts.**

## Ground rules (always)

- **Scan first.** Run `scan.py` on the folder before changing anything and tell the user what it found, in plain words.
- **Preview, then apply.** Every script that changes files only previews unless given `--apply`. Show the preview, and get a yes before running with `--apply` on more than a handful of files. If the user already said to go ahead and apply, that is the yes.
- **Nothing is deleted.** `takeout.py` only reads the zips. `organize.py` copies by default (`--move` only if the user asks), `dupes.py` moves extra copies into a folder the user reviews. Never delete photos yourself, and never suggest deleting originals before the user has checked the new copies.
- **Undo exists.** Every `--apply` run writes an undo journal and prints its path; give that path to the user. `undo.py JOURNAL --apply` reverses it byte for byte.
- **Time zones matter.** Takeout JSON and Android videos store UTC; EXIF stores local time. Ask where the photos were taken when it changes the result (a trip abroad, a move), and pass `--tz Area/City`. Without `--tz` the computer's zone is used, and the report says so. `scan.py` lists files that look like they were taken in another zone (GPS far away, or a file name time a whole number of hours off): run `fix_dates.py` on just those files with that place's `--tz` first, then on the whole folder for the rest.
- **Report every number** the script printed: files changed, left alone, failed, and files that could only get a file time. Don't summarize a warning away.
- Photos are personal. Don't upload them anywhere or read their contents beyond what the scripts report. GPS from Takeout is written back only into the user's own files (`--no-gps` to skip).

## Running the scripts

Scripts live in `scripts/` next to this file and need only Python 3.9+. Paths here are relative to this skill's folder: run from there or use full paths, for example `python3 scripts/scan.py ~/Downloads/Takeout`. Every script has `--help`, prints markdown by default and JSON with `--json`. Exit codes: 0 done, 1 bad input (the message says why), 2 bad arguments. On Windows, use `py` (or `python`) if `python3` isn't found.

**The user didn't say where the file is?** Don't ask for a path. Run `scan.py` with no file (or `find_files.py`, with a folder to look in another place): it lists the likely files in Downloads, Desktop and Documents, newest first, with the next command. Name the one you are about to use, so the user can say if it's the wrong one. It reads only file names and the names inside zips.

Folders are searched recursively. Hidden folders and the `.photo-date-fixer` journal folder are skipped.

No code execution available? Explain what the scripts would do and point the user to the repository; do not invent dates.

## Which script for which request

| The user says | Run |
|---|---|
| "What's wrong with my photo dates?", "which photos have no date?" | `scan.py FOLDER` (add `--files` to list every file) |
| "Fix my Google Takeout photos", and the export is still in zips (`takeout-...-001.zip`) | `takeout.py ZIP --to DEST` then `--apply`: no unzipping, all parts at once, dated folders out |
| "Fix my Google Takeout photos", already unzipped; "dates are wrong after leaving Google Photos" | `fix_dates.py TAKEOUT --file-times` then add `--apply` (see `references/google-takeout.md`) |
| "WhatsApp / Signal photos have the wrong date" | `fix_dates.py FOLDER --from filename` then `--apply` |
| "My camera clock was 1 hour off", "camera still on home time" | `fix_dates.py FOLDER --shift +1h` (or `-7h`, `+1d`) then `--apply` |
| "These scans are from Christmas 1987" | `fix_dates.py FOLDER --set "1987-12-25 12:00"` then `--apply` (with no time given, use 12:00: noon keeps the day right in any zone) |
| "Change the date taken" of specific files | `fix_dates.py FILE... --set "..."` or `--shift ...` |
| "Finder/Explorer sorts them wrong" (dates inside are right) | `fix_dates.py FOLDER --file-times-only --apply` |
| "Organize photos by date taken into folders" | `organize.py FOLDER --to DEST` then `--apply` |
| "Rename photos by date taken" | `organize.py FOLDER --to DEST --rename "{date} {time}"` |
| "Find duplicate photos" | `dupes.py FOLDER`, then `--move-to DUPES_FOLDER --apply` |
| "Undo that" | `undo.py FOLDER` lists the journals in that folder and every subfolder, newest last; `undo.py JOURNAL --apply` for each, newest first |

## Workflow

**Google Takeout zips?** Don't unzip them. `takeout.py` does the whole job in one command: pass one zip and it finds the other parts, matches photos to their JSON across parts, writes the dates into new copies in `--to`, keeps one copy of photos repeated in albums and sorts them into year and month folders. Preview, ask for the destination and the time zone if they matter, then `--apply`. If it says a part is missing or can't be read, tell the user to download that part into the same folder and run the same command again: it only adds what's missing. Then go to step 6. For everything else:

1. **Scan**: `python3 scripts/scan.py FOLDER`. Read "Issues found" and "Suggested next steps".
2. **Ask only what changes the result**: the time zone if UTC sources are involved and the user may not be in the computer's zone; a date for files with no date anywhere; copy or move.
3. **Fix dates**: `fix_dates.py FOLDER --file-times` (preview) then the same with `--apply`. Default `--from auto` fills in files that have no date inside them from Takeout JSON or the file name, and leaves files that already have one alone (`--overwrite` to replace); `--file-times` also corrects the modified time of those. Files that could only get a file time need `--use-mtime` in later `scan.py` and `organize.py` runs, or they count as having no date.
4. **Duplicates**: `dupes.py FOLDER`. Takeout albums repeat the photos in "Photos from YYYY" folders; the year-folder copy is kept.
5. **Organize**: `organize.py FOLDER --to DEST` (preview) then `--apply`.
6. **Report** in this shape:

```markdown
**Done:** <one line: what changed and where>

| | Files |
|---|---|
| Dates written into the file | ... |
| File time only | ... |
| Left alone (already right) | ... |
| No date found | ... |
| Duplicates moved aside (if run) | ... |
| Copied or moved into folders (if run) | ... |

- <each warning or note, in plain words>

Undo: <the undo command each script printed, newest run first>
```

For several runs or requests, give one block per request.

Run in this order: fix dates, then duplicates, then organize. Fixing first lets organize sort by the right date.

## How dates are chosen

Best first: EXIF date taken, the video's own creation date, the Google Takeout JSON, a date in the file name, the EXIF modify date. The file's modified time is used only with `--from mtime` or `--use-mtime`, because it is usually the copy or download date. A WhatsApp-style name beats a Takeout time more than a day away (Google often records the upload time for photos with no EXIF). Details, the patterns recognized and what each format can store: `references/date-sources.md` and `references/formats.md`.

## Limits to tell the user about

- Where the date goes: JPEG and PNG files with no EXIF get a new EXIF block; any JPEG, PNG, HEIC, WebP, TIFF or RAW file that already has an EXIF date field has it overwritten in place; MP4 and MOV get their movie header. Files with EXIF but no date-taken field (some scans and edited exports), HEIC, WebP or RAW without EXIF, GIF, AVI, MKV and CR3 get the file's modified time only. The report counts these.
- Photos with no date anywhere stay in "Unknown date/" until the user gives one.
- `organize.py` keeps original names (including Takeout's `(1)`) unless `--rename` is given.
- Sources that disagree by more than a day are listed by `scan.py`; the file's own EXIF wins unless the user says otherwise.

## References

- `references/google-takeout.md`: Takeout folder layout, JSON file name quirks, multi-zip exports, moving to iCloud or a Mac.
- `references/date-sources.md`: where dates come from, priority, file name patterns, time zones, cameras that were never set.
- `references/formats.md`: what is read and written for each file type, and how undo works.
