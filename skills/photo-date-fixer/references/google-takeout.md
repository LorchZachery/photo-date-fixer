# Google Takeout photos

Google Photos exports through Google Takeout (takeout.google.com). The photos come out with a separate JSON file next to each one, and many photos lose their date inside the file: Google keeps the date taken in the JSON. Apple Photos, iCloud, Finder, Windows Explorer and most photo apps never read those JSON files, so after an import everything looks like it was taken on the day of the download.

## Still in zips: takeout.py

```bash
python3 scripts/takeout.py ~/Downloads/takeout-20260101T120000Z-001.zip --tz America/Denver                                  # preview
python3 scripts/takeout.py ~/Downloads/takeout-20260101T120000Z-001.zip --tz America/Denver --to ~/Pictures/Google --apply
```

- One zip is enough: the other parts with the same `takeout-DATE` name in that folder are read too. A folder works as well (its newest export). Parts in different folders: list them all.
- It needs free space for the photos once, not twice, because nothing is unpacked. It checks this first.
- **Missing or damaged part**: the report names it. Photos whose JSON is in that part go to `Unknown date/`. Download the part again into the same folder and run the same command: it moves those photos to the right month, dates them, and adds what's new. The same goes for a run that was stopped.
- Photos in the Google Photos trash are left out (`--include-trash` to keep them), and so are files from other Google products in the same export.
- Undo: the journal in `DEST/.photo-date-fixer/`. It needs the zips to still be where they were, so no copy is deleted without its original.
- `.tgz` exports are not read directly: unpack them all into one folder and follow the steps below.

## Already unzipped

1. **Extract every zip into the same folder.** A large export is split into several `takeout-...-001.zip`, `-002.zip` files, and a photo and its JSON can land in different zips. Extracting them all into one `Takeout/` folder merges the matching paths back together. `scan.py` lists files in Takeout folders that have no JSON; that is the usual cause.
2. Leave the folder structure as it is: `Takeout/Google Photos/Photos from 2019/`, album folders, and the JSON files beside their photos.
3. Free space: copying with `organize.py` needs as much free space again as the export. Use `--move` only when the user is happy to move the files out of the Takeout folder.

## Workflow

```bash
python3 scripts/scan.py ~/Downloads/Takeout
python3 scripts/fix_dates.py ~/Downloads/Takeout --tz America/Denver --file-times            # preview
python3 scripts/fix_dates.py ~/Downloads/Takeout --tz America/Denver --file-times --apply
python3 scripts/dupes.py ~/Downloads/Takeout --move-to ~/Pictures/Takeout-duplicates --apply
python3 scripts/organize.py ~/Downloads/Takeout --to ~/Pictures/Library --apply
```

Then import `~/Pictures/Library` into Apple Photos, iCloud, Immich, Lightroom or wherever the user is moving to.

## What the JSON holds

```json
{"title": "IMG_1234.jpg",
 "photoTakenTime": {"timestamp": "1420113600", "formatted": "Jan 1, 2015, 12:00:00 PM UTC"},
 "creationTime":  {"timestamp": "1700000000", ...},
 "geoData":       {"latitude": 47.6, "longitude": -122.3, "altitude": 0.0, ...},
 "geoDataExif":   {...}}
```

- `photoTakenTime` is the date taken in **UTC** (seconds since 1970). EXIF stores local time, so the scripts convert it with `--tz` (default: the computer's zone, with daylight saving for each date). A trip abroad is the classic case for passing the zone of the trip: `scan.py` lists files whose GPS is far from the zone used. Run `fix_dates.py` on those files (or their album folder) with the trip's `--tz` first; the later run on the whole export leaves them alone because they then have a date inside.
- `creationTime` is the upload time. It is never used as the date taken.
- `geoData` of 0, 0 means "no location". Real coordinates are written into new EXIF blocks unless `--no-gps`.

## JSON file name quirks (all handled)

| Photo | JSON |
|---|---|
| `IMG_1234.jpg` | `IMG_1234.jpg.json` (older exports) |
| `IMG_1234.jpg` | `IMG_1234.jpg.supplemental-metadata.json` (exports from 2024 on) |
| `IMG_20210305_123456789.jpg` | `IMG_20210305_123456789.jpg.supplemental-me.json`: names are cut at 51 characters, so the suffix can be shortened to anything down to `.s.json` |
| a 60-character name | the first 46 characters + `.json` |
| `IMG_1234(1).jpg` (second photo with the same name) | `IMG_1234.jpg(1).json` or `IMG_1234.jpg.supplemental-metadata(1).json`: the number moves to the end |
| `IMG_1234-edited.jpg` (also `-bearbeitet`, `-modifié`, `-editado`...) | the original's JSON |
| `IMG_1234.MP4` (Live Photo or Motion Photo video) | `IMG_1234.HEIC.json`: the still's JSON |
| anything else | the JSON whose `title` field matches |

## Duplicates in Takeout

Each album folder repeats photos that are also in the "Photos from YYYY" folders, as byte-identical copies. `dupes.py` keeps the year-folder copy and moves the album copies aside, each with its own JSON. Albums themselves are not recreated; tell the user if album membership matters to them (the album folders show it).

## WhatsApp photos inside Takeout

WhatsApp strips EXIF, and Google records the upload time for such photos. When the file name has a date (`IMG-20150704-WA0001.jpg`) more than a day away from the JSON time, the name wins. The name has no time of day, so these get midnight.
