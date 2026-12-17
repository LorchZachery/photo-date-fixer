# Where dates come from

## Priority (best first)

| Source | Label in reports | Notes |
|---|---|---|
| EXIF DateTimeOriginal (or DateTimeDigitized) | EXIF date taken | Local time. OffsetTimeOriginal (+02:00) when the camera wrote it. |
| Apple `com.apple.quicktime.creationdate` | video creation date (Apple) | iPhone videos. Local time with its offset. |
| MP4/MOV movie header (mvhd) | video header (UTC) | UTC by the spec. Android phones write UTC; some older cameras write local time into it, which shows up as a fixed hour shift. |
| Google Takeout JSON `photoTakenTime` | Google Takeout JSON | UTC. |
| File name | file name | See patterns below. WhatsApp names have a date only. |
| EXIF DateTime (0x0132) | EXIF modify date | Often the edit date. Used only when nothing better exists. |
| PNG `Creation Time` text | PNG creation text | Rare. |
| File modified time | file modified time | Only with `--from mtime` / `--use-mtime`: it is usually the copy or download date. |

A WhatsApp-style date in the file name beats a Takeout time more than a day away, because Google records the upload time for photos that had no EXIF.

Dates before 1826 or in the future are ignored, and `0000:00:00 00:00:00` counts as no date.

## File name patterns recognized

- Phones: `IMG_20210305_123456.jpg`, `PXL_20210305_123456789.jpg`, `VID_20210305_123456.mp4`, Samsung `20210305_123456.jpg`
- WhatsApp: `IMG-20210305-WA0001.jpg`, `VID-20210305-WA0012.mp4` (date only), `WhatsApp Image 2021-03-05 at 12.34.56.jpeg`
- Screenshots: `Screenshot 2021-03-05 at 12.34.56.png`, `Screenshot_20210305-123456.png`, `Screenshot_2021-03-05-12-34-56-123_com.app.jpg`
- Signal: `signal-2021-03-05-123456.jpg`
- Any name with `YYYY-MM-DD`, `YYYY_MM_DD` or `YYYYMMDD`, with an optional time.

Plain camera names (`IMG_1234.JPG`, `DSC01234.JPG`) have no date.

## Time zones

EXIF stores the local time on the camera's clock, with no zone unless OffsetTimeOriginal is present. Takeout JSON and most MP4 headers store UTC. To turn UTC into the local time that EXIF expects, the scripts need a zone:

- `--tz America/Denver` (an IANA name, with daylight saving for each date)
- `--tz +02:00` (a fixed offset; always works, also on Windows without tzdata)
- nothing: the computer's zone, and the report names it

When the photos were taken somewhere else (a trip), pass that place's zone. When the camera clock itself was wrong, `fix_dates.py --shift` moves every date field by the same amount.

## Cameras whose clock was never set

Dates at midnight on New Year's Day of 1970, 1980, 2000-2005, 2010, 2015 or 2016 are what cameras show after a battery change. `scan.py` lists them. If the user knows roughly when they were taken, use `--shift` (keeps the order and spacing of the photos) or `--set`.

## Sources that disagree

`scan.py` lists files where another source is more than a day away from the one used. Common causes: a file name from a different app or a re-download, a Takeout upload date, a camera clock set to the wrong year. (The EXIF modify date is not compared: a later edit is normal.) The file's own EXIF wins; use `fix_dates.py --from takeout --overwrite` or `--from filename --overwrite` only when the user is sure the other source is right.
