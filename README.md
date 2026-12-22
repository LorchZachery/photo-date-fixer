# Photo Date Fixer: Google Takeout Photos Metadata Fixer, Fix Wrong Photo Dates, Organize Photos by Date Taken

An open-source **AI agent skill** that fixes the "date taken" of your photos and videos. Point your AI assistant at a folder and ask in plain words: fix the dates on my Google Takeout export, my WhatsApp photos all say the wrong day, my camera was an hour off on vacation, these scans are from Christmas 1987, sort everything into year and month folders, find my duplicate photos.

A chat assistant can't see a photo's metadata, and it can't edit thousands of files. This skill gives it **tested Python scripts** that read the date from inside each file (EXIF, video headers, Google Takeout JSON, file names), write the right date back without re-encoding anything, and report exactly what changed. Every change can be undone byte for byte.

Works with **Claude Code, Claude.ai, ChatGPT, OpenAI Codex, Cursor, GitHub Copilot, Gemini CLI** and any agent that supports the open [Agent Skills](https://agentskills.io) format. The scripts are plain Python 3.9+ with no dependencies, and work offline on macOS, Windows and Linux.

Guide and FAQ: [lorchlabs.com/skills/photo-date-fixer](https://lorchlabs.com/skills/photo-date-fixer)

**Quick install** for Claude Code, Codex, Cursor, GitHub Copilot, Gemini CLI and other agents:

```bash
npx skills add LorchZachery/photo-date-fixer
```

The Claude Code plugin, Claude.ai and ChatGPT steps are under [Install](#install).

## Questions it answers

### How do I fix Google Takeout photo dates? What are the JSON files?
Google Photos exports each photo with a separate JSON file (`IMG_1234.jpg.json` or `IMG_1234.jpg.supplemental-metadata.json`) that holds the date taken and the location, and many photos lose their date inside the file. Apple Photos, iCloud, Finder and Windows never read those JSON files, so after moving from Google Photos to iCloud or a hard drive everything shows the download date. `fix_dates.py` matches every photo and video to its JSON, including the truncated names (`.supplemental-me.json`), the moved duplicate numbers (`IMG_1234.jpg(1).json`), `-edited` copies and Live Photo videos, and writes the date (and GPS) into the file.

### Do I have to unzip all the Google Takeout files first?
No. `takeout.py` reads the `takeout-...-001.zip`, `-002.zip` files directly. Give it one and it finds the rest, matches every photo to its JSON even when they landed in different zips, writes the dates into new copies, keeps one copy of photos repeated in albums and sorts everything into year and month folders. The zips stay as they are. If a part is missing or didn't finish downloading, it tells you which one, and running it again adds only what was missing.

### Why do my WhatsApp photos have the wrong date?
WhatsApp strips the date from photos it sends. The date is still in the file name (`IMG-20210305-WA0001.jpg`), and `fix_dates.py --from filename` writes it into the photo. It also reads phone, screenshot and Signal names like `PXL_20210305_123456789.jpg` and `Screenshot 2021-03-05 at 12.34.56.png`.

### How do I edit the photo date and time? How do I change the date taken in batch?
`fix_dates.py --set "1987-12-25 10:00"` gives a folder of scans one date. `fix_dates.py --shift +7h` moves every date by the same amount, for a camera whose clock was wrong or still on home time during a trip. Each EXIF date field moves from its own value, so photos keep their order and spacing.

### How do I organize photos by date taken into folders?
`organize.py --to ~/Pictures/Library` copies (or with `--move`, moves) photos and videos into `2021/2021-03/` folders, or any pattern you like (`{year}/{month_name}`, `{year}/{camera}`). `--rename "{date} {time}"` renames photos by date taken. Live Photo videos and `.xmp`/`.aae` sidecars travel with their photo.

### How do I sort photos by date taken on iPhone, Mac, Windows or Android?
Apple Photos, Google Photos, Windows Photos and most Android galleries sort by the date taken stored inside each file, so photos sort wrong when that date is missing or off. Fix the dates first (`scan.py` shows which files need it, `fix_dates.py` writes them), then import again and they sort in the right order. For plain folders on a Mac, Windows PC or drive, `organize.py` sorts photos by date taken into year and month folders.

### How do I find duplicate photos?
`dupes.py` finds byte-identical copies (size, then a SHA-256 hash) and keeps the best copy in each group. With `--move-to` it moves the extra copies into a folder you review; it never deletes anything. `--similar` also lists near-duplicates with the same date taken and size.

### Which of my photos have no date, or the wrong one?
`scan.py` reports where each file's date comes from, which files have no date anywhere, sources that disagree, cameras whose clock was never set (midnight on 2000-01-01), Takeout photos missing their JSON, and the next step to run.

## Example output

A small test export with the usual Takeout problems, `fix_dates.py Takeout --tz America/Denver --apply`:

```text
7 files checked. Changed the date taken of 4 files.

| File                           | Date now | New date            | From                | Written as                             |
| IMG-20150704-WA0001.jpg        | none     | 2015-07-04 00:00:00 | file name           | new EXIF block, file time              |
| IMG_0002.jpg                   | none     | 2015-01-01 05:00:00 | Google Takeout JSON | new EXIF block with GPS, file time     |
| Screenshot_20150801-101112.png | none     | 2015-08-01 10:11:12 | file name           | new PNG EXIF chunk, file time          |
| VID_0003.mp4                   | none     | 2015-05-30 09:33:20 | Google Takeout JSON | movie header creation time, file time  |

- IMG-20150704-WA0001.jpg: file name date used: the Takeout time is 2023-11-14, likely the upload date

Left alone
- 2 files: date taken already inside the file
- 1 file: no Takeout JSON and no date in the file name

Undo journal: Takeout/.photo-date-fixer/undo-fix_dates-20261217-205943.jsonl (8 changes).
```

## Install

### Claude Code, Codex, Cursor, GitHub Copilot, Gemini CLI and other agents

```bash
npx skills add LorchZachery/photo-date-fixer
```

This uses the open-source [`skills`](https://github.com/vercel-labs/skills) installer (needs Node.js) and asks which agents to install for.

### Claude Code plugin

```text
/plugin marketplace add LorchZachery/photo-date-fixer
/plugin install photo-date-fixer@photo-date-fixer
```

### Claude.ai and the Claude desktop app

1. Download `photo-date-fixer.zip` from this repo's [Releases](https://github.com/LorchZachery/photo-date-fixer/releases) page.
2. In Claude, open **Customize > Skills** (on some plans and versions this is under **Settings**), choose **Add**, then **Upload skill**, and select the zip.
3. Turn the skill on. Skills need code execution enabled; on Team and Enterprise plans an admin may need to allow uploads.

Fixing files on your own computer works best in an agent that runs there (Claude Code, Codex, Cursor, the Claude desktop app with a folder connected). In a web chat, upload the photos and download the fixed copies.

### ChatGPT

1. Download `photo-date-fixer.zip` from [Releases](https://github.com/LorchZachery/photo-date-fixer/releases).
2. In ChatGPT, open **Skills** (at the time of writing: **Plugins** in the sidebar, then the **Skills** tab), choose **Add**, then **Upload from your computer**.
3. Skills in ChatGPT are currently available on Business, Enterprise, Healthcare and Edu workspaces, and a workspace admin may need to enable skill uploads. Menu names change; check OpenAI's help center if yours differ.

### Manual install

Copy the `skills/photo-date-fixer` folder into your agent's skills folder (for example `~/.claude/skills/` for Claude Code).

## How to use it

Point to your folder and just ask, for example:

- "I downloaded my Google Photos with Takeout and every photo says today's date. Fix it."
- "I have eight takeout zips in Downloads. Turn them into folders by month with the right dates."
- "Get my Google Photos export ready to import into iCloud."
- "My WhatsApp photos are all dated the day I backed up my phone."
- "My camera was still on Denver time in Italy. Move the dates forward 8 hours."
- "Organize ~/Pictures/Phone into year and month folders and rename them by date."
- "Find duplicate photos in my Pictures folder."

## The scripts

All in `skills/photo-date-fixer/scripts/`, Python 3.9+ standard library only, each with `--help`, a markdown report by default and `--json`:

| Script | What it does |
|---|---|
| `scan.py` | Read every file's date and its source; list files with no date, conflicts, unset camera clocks and Takeout photos without JSON; suggest fixes. Changes nothing. |
| `takeout.py` | Turn Google Takeout zips into dated folders without unzipping: all parts, dates and GPS from the JSON, album copies kept once |
| `fix_dates.py` | Write the date taken from Takeout JSON or the file name (`--from`), shift it (`--shift`), set it (`--set`), or only fix file times (`--file-times-only`) |
| `organize.py` | Copy or move into dated folders, optionally renaming by date taken; Live Photos and sidecars stay together |
| `dupes.py` | Find byte-identical duplicates and move the extra copies aside; list near-duplicates |
| `undo.py` | List undo journals and reverse any run |

Reads EXIF from JPEG, HEIC/HEIF/AVIF, PNG, WebP, TIFF and RAW (DNG, CR2, NEF, ARW, ORF, RW2, PEF, SRW, RAF), and dates from MP4/MOV headers, Google Takeout JSON and file names. Dates are written in place with the same number of bytes, so maker notes, thumbnails and pixels never change; JPEG and PNG files with no EXIF get a small new EXIF block. See [`references/formats.md`](skills/photo-date-fixer/references/formats.md) for each format.

Every script previews unless you pass `--apply`. Exit code 1 means bad input or arguments, with the reason.

Run the tests with `python3 -m unittest discover -s tests`. They build real JPEG, HEIC, PNG, WebP, TIFF and MP4/MOV files, check every reader and writer, every Takeout naming quirk, the file name patterns, time zones with daylight saving, damaged files, and that undo restores every byte.

## FAQ

**Does it change my original photos?**
Only `fix_dates.py --apply` edits files, and only their date fields (plus GPS from Takeout when it adds a new EXIF block). The image is never re-encoded. Everything it changes is recorded in an undo journal, and `undo.py` puts the exact old bytes back. `organize.py` copies unless you ask it to move, `takeout.py` only reads your zips, and nothing ever deletes a photo of yours.

**Why do Takeout photos show the wrong time by a few hours?**
Google stores the date taken in UTC. Photos store local time. The scripts convert with your computer's time zone, or the one you pass with `--tz America/Denver` (for example when the photos are from a trip).

**What about HEIC photos from an iPhone?**
HEIC photos almost always keep their EXIF date, and it is read and can be shifted or set in place. A HEIC without an EXIF date field gets the correct file time instead; the report counts these.

**Does it work for videos?**
Yes. MP4 and MOV dates come from the movie header and Apple's creation date, and are written back there.

**Does Google Takeout delete my photos or data?**
No. Takeout makes a copy for you to download; your Google Photos library stays as it is. This skill only works on the downloaded copy, on your own computer.

**Does it need an API key, an account or the internet?**
No. Everything runs on your computer and nothing is uploaded.

**Will Apple Photos or iCloud use the fixed dates?**
Apple Photos reads the EXIF date taken for photos and the creation date for videos, which is where the dates are written. Files that could only get a file time are listed in the report.

## License

[MIT](LICENSE)

More free skills from Lorch Labs: [GPX file fixer (merge and convert GPX)](https://github.com/LorchZachery/gpx-file-fixer) · [Printable topo map (GPX to PDF map)](https://github.com/LorchZachery/printable-topo-map) · [Backcountry trip planner (hiking time calculator)](https://github.com/LorchZachery/backcountry-trip-planner) · [App store age verification (Texas SB 2420, California AB 1043)](https://github.com/LorchZachery/app-store-age-verification) · [App business review (legal review and launch checklist)](https://github.com/LorchZachery/app-business-review) · [Android developer verification (package name and signing key)](https://github.com/LorchZachery/android-developer-verification)

<sub>Made by Lorch Labs LLC · [lorchlabs.com](https://lorchlabs.com) · [admin@lorchlabs.com](mailto:admin@lorchlabs.com)</sub>
