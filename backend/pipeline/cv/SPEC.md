# CV Telemetry Spec (vision pipeline v0.2, Part 1: broadcast overlay and pole-lap sync)

This pipeline reconstructs per-frame telemetry from onboard video. Change this file first, then the code.

The pipeline is being built in two parts:

| Part | Signals | Method | Status |
|---|---|---|---|
| **1. Broadcast overlay** | speed, gear, throttle, brake | Read the TV graphics drawn on the onboard feed | Built; no public footage with the graphic found yet |
| **1b. Pole-lap sync** | speed, gear, throttle, brake, rpm, DRS (official) + lap clock, sector splits (read) | Read the lap timer in F1's YouTube pole-lap videos and stamp official telemetry onto video time | **This version** |
| 2. Scene | steering angle, racing line | Steering-wheel rotation in the onboard view; car position placed onto the track map | Not started |

Part 1 is checked against the official timing feed (OpenF1, 2023 onwards), the same feed the signature pipeline uses. Part 2 has no public ground truth for steering, which is why the signature pipeline's Steering Smoothness axis stays empty until Part 2 exists (see `../signature/SPEC.md`).

## Running it

```bash
cd backend/pipeline
.venv/bin/pip install -r cv/requirements.txt      # also needs: brew install ffmpeg tesseract
cd cv
# 1. Check that a profile lines up with the footage (writes a PNG with the boxes and what each one reads)
../.venv/bin/python calibrate.py --source <file-or-url> --profile f1-onboard-2024 --at 30
# 2. Extract a lap
../.venv/bin/python extract.py --source <file-or-url> --profile f1-onboard-2024 --start 12.0 --end 105.0 --out data/runs/<run-id>.json
# 3. Compare against OpenF1 (2023+ only)
../.venv/bin/python validate.py data/runs/<run-id>.json --session-key 9496 --driver 1 --lap 22
# Pole-lap videos (lap timer only): sync official telemetry to the video
../.venv/bin/python polelap.py --source https://www.youtube.com/watch?v=SHEVifntgl0 --profile f1-yt-pole-lap-2024 \
    --year 2024 --country Japan --driver 1 --out data/runs/2024-japan-q-ver-pole.json
# Unit tests (synthetic frames, no footage needed)
../.venv/bin/python -m unittest discover -s tests
```

## Input footage

`--source` takes either:

- **A local file** (MP4, MOV, MKV, WEBM). Read in place.
- **A URL** (YouTube, formula1.com video pages, anything yt-dlp supports). Downloaded once with yt-dlp into `data/videos/<sha1-of-url>.<ext>`; later runs reuse the file. Video files are never committed (`data/videos/` is ignored). Downloads are video-only; `source.download_audio(url)` fetches the audio track separately into `data/audio/` (also ignored) for `audio_sync.py`. If a site asks the client to sign in or prove it is not a bot, the download fails and the pipeline does not work around it.

Video is only an input. The pipeline never republishes footage; its outputs are numbers.

The footage must show the telemetry graphic (speed, gear, throttle, brake). Not every onboard does: the "Pirelli Pole Position Award" lap videos on F1's YouTube channel (checked: 2024 Japanese GP, Verstappen) show only a lap timer, so they cannot be read. Check a frame with `calibrate.py` before extracting.

## Overlay profiles

The broadcast graphics change between seasons and between feeds (F1 TV onboard, the F1 YouTube channel, F2/F3 feeds). Each layout is a JSON profile in `profiles/`:

```json
{
  "name": "f1-onboard-2024",
  "calibrated": false,
  "rois": {
    "speed":    {"kind": "digits", "box": [x, y, w, h], "min": 0, "max": 380},
    "gear":     {"kind": "digits", "box": [x, y, w, h], "min": 1, "max": 8},
    "throttle": {"kind": "bar", "box": [x, y, w, h], "axis": "x", "origin": "start", "hsv_low": [h, s, v], "hsv_high": [h, s, v]},
    "brake":    {"kind": "bar", "box": [...], ...}
  }
}
```

- Boxes are fractions of the frame (`0..1`) so a profile works at any resolution of the same feed.
- `axis` is the direction the bar fills (`x` horizontal, `y` vertical); `origin` is the end it fills from (`start` = left/top, `end` = right/bottom).
- `hsv_low` / `hsv_high` are OpenCV HSV ranges (H 0-179, S and V 0-255) for the bar's filled colour.
- `glyphs` (optional) names a reviewed glyph library file next to the profile (see "Digit reading").
- A profile is `"calibrated": false` until someone has run `calibrate.py` on real footage of that feed and confirmed every box. `extract.py` refuses an uncalibrated profile unless `--allow-uncalibrated` is given, and records the flag in its output.

## Readers

| Signal | Reader | Output |
|---|---|---|
| Speed | See "Digit reading" below. | integer km/h, or empty |
| Gear | Same as speed; `N`/`R` and anything outside 1-8 are empty. | 1-8, or empty |
| Lap timer (`laptime`) | Same as speed, up to six characters. See "Pole-lap videos". | running clock (tenths) or a split (thousandths), seconds |
| Throttle, brake | Pixels inside the HSV range form a mask; each column (or row, for vertical bars) counts as filled when at least 50% of its pixels are in range. Fill = length of the filled run that starts at the origin (bridging gaps of up to 2% of the bar), divided by the bar length. | 0-100 |

A digit read outside the ROI's `min`/`max` is treated as empty.

### Digit reading

Running Tesseract on every frame is too slow (about 130 ms per call) and it confuses some characters, so digits are read by template matching against a **glyph library**: the set of character shapes in that feed's font.

1. The crop is converted to grayscale and Otsu-thresholded, inverted if needed so digits are dark on white. A whole-crop result cache (keyed on the thresholded pixels) skips everything below when the number has not changed.
2. Characters are separated as connected components, left to right. Components touching the crop edge are dropped (box borders, digits the box cuts off), so **profile boxes need a few pixels of margin around the digits**. Components shorter than 35% of the crop height or 60% of the tallest component are noise (specks, punctuation, dotted backgrounds); pieces overlapping horizontally are merged. A component wider than 1.1x its height is several characters touching (tight italic fonts, "44"): it is cut at the columns with the least ink, into as many pieces as the median character width implies. More characters than the reader expects (three for speed and gear) means the box is not on a number: empty.
3. Each character is resized to 16x24 and compared with every library shape by normalised correlation. A shape matches at correlation >= 0.90 when its width/height ratio is within 25%.
4. **Learning mode** (no reviewed library): a new shape is read once by Tesseract as a single character, and the whole number is read once as a line. The new shape gets a label only if both readers agree, or if only the line reader produced one and the line agrees with every shape already labelled. Otherwise it stays unlabelled and is retried on up to five later instances. A number containing an unlabelled shape is empty, never guessed.
5. **Reviewed mode**: `calibrate.py` saves every shape it saw with its label to `glyphs.json` and draws them in `glyphs.png`. After a person checks and corrects the labels, the file goes next to the profile and the profile's `"glyphs"` field points at it. Extraction then uses template matching only, with no Tesseract; a shape not in the library reads as empty. Runs record which library they used.

On synthetic 1080p frames with JPEG compression noise, learning mode read 400 of 400 speeds correctly at 6.7 ms per frame, with 20 Tesseract calls in total.

## Cleaning

Applied to the raw per-frame reads, in this order:

1. **Speed outliers.** A read is rejected if it differs from the median of its neighbours within +/-0.2 s by more than a car could change speed in that time: 70 m/s² (about 7 g) over half the window, plus 3 km/h for rounding, which is 28 km/h. F1 peak braking is about 5-6 g, so this only removes misreads (for example a dropped digit turning 312 into 31, or 312 read as 212). A read with fewer than two valid neighbours is kept.
2. **Speed gaps** of up to 0.5 s are linearly interpolated. Longer gaps stay empty.
3. **Gear** takes the mode of a +/-2 frame window, so single-frame misreads vanish but real shifts (which hold for many frames) survive.
4. **Throttle and brake** take the median of a +/-1 frame window.

The output keeps the raw reads alongside the cleaned values, so cleaning can be revised without re-reading video.

## Output (`data/runs/<run-id>.json`)

Field names follow the "CV pipeline as a data provider" section of `design-system.md`.

| Field | Meaning |
|---|---|
| `cv_pipeline_version` | `cv-0.2.0` (v0.2: touching characters split, specks dropped, lap timer reader). Bumped whenever readers or cleaning change; old runs are re-processed. |
| `processing_date` | UTC ISO timestamp. |
| `source` | `{kind: "file" or "url", path, url, title, fps, width, height, duration_s}` |
| `profile` | Profile name and whether it was calibrated. |
| `window` | Video start and end seconds that were analysed. |
| `frames_analyzed` | Frames read. |
| `confidence_score` | Mean over frames of the share of the four signals that produced a valid read before cleaning (0-1). |
| `coverage` | Per signal, the share of frames with a valid raw read and with a cleaned value. |
| `samples` | Arrays of equal length: `t` (seconds from window start), `speed_kmh`, `gear`, `throttle`, `brake`, `distance_m` (integrated from cleaned speed), and `raw_*` for each signal. Empty values are `null`. |

Samples are at the video frame rate (typically 25-60 Hz). The design system's stored resolution is 10-50 Hz; downsampling is left to the consumer.

## Validation against OpenF1

`validate.py` compares a run with OpenF1 `car_data` for the same driver and lap (2023 onwards).

1. Fetch the lap's `date_start` and `lap_duration` from `/laps`, then `car_data` from 10 s before to 10 s after the lap.
2. **Alignment.** The video clock and the timing clock are unrelated, so the offset is found from speed alone: every offset at which at least half the lap overlaps the clip is tried in 0.1 s steps, then +/-0.2 s around the best one in 0.01 s steps, and the offset with the lowest mean absolute speed error wins. It is stored as `lap_start_in_window_s`.
3. CV values are interpolated onto OpenF1's sample times (about 3.7 Hz) inside the lap.
4. Metrics, written to the run file under `validation`:

| Metric | Pass threshold (v0.1) |
|---|---|
| Speed mean absolute error | <= 3 km/h |
| Speed bias (CV minus OpenF1) | within +/-2 km/h |
| Gear agreement (same gear) | >= 95% |
| Throttle mean absolute error (0-100) | <= 8 |
| Brake agreement (CV brake > 10 vs OpenF1 brake on) | >= 90% |
| CV coverage of the lap | >= 90% of OpenF1 samples have a CV value |

The thresholds are first estimates and will be revisited after the first calibrated runs. OpenF1 brake is on/off only, so only brake timing can be validated, not brake pressure; the CV brake bar value is reported as-is.

Known limitations:

- OpenF1 samples at about 3.7 Hz and is itself interpolated in places, so short events (a 0.1 s throttle blip) can disagree for reasons that are not CV errors.
- The broadcast throttle and brake bars are drawn by the broadcaster from the same timing feed and may be smoothed or lagged. A constant lag shows up as a throttle/brake offset that alignment on speed does not remove; it is reported as `throttle_lag_s` (the shift that best aligns throttle once speed is aligned).
- Pre-2023 footage cannot be validated this way because OpenF1 starts in 2023.

## Pole-lap videos

The "Pirelli Pole Position Award" videos on F1's YouTube channel are the most complete public onboard laps, but they carry no telemetry graphic: only a lap-timer box (driver, running lap time, sector bar). `polelap.py` turns them into synced telemetry anyway:

1. **Read the timer on every frame** (profile `f1-yt-pole-lap-2024`, roi kind `laptime`). The format follows from the digit count, since `.` and `:` are too small to segment: 2-4 digits are the running clock (`S.s`, `SS.s`, `M:SS.s`), 5-6 digits are a split (`SS.sss`, `M:SS.sss`). A crop is only read when its 3-pixel border is flat (grey std <= 2.5): the box is on screen, not sliding in or replaced by an end card.
2. **Fit the lap clock.** The clock shows tenths, truncated, so each new value first appears on the frame where the lap reaches it; `video_t - value` at those change points is the lap start in video time. Only change points whose previous frame was also a clean running read are used. At each whole-second rollover the graphic redraws the tenths before the seconds for a frame or two (10.9 -> "10.0" -> 11.0); a run of reads that goes backwards is dropped as a rollover frame.
3. **Read the splits.** At each timing line the timer shows the official split for about four seconds (sector 1, sector 2, sector 3, then the lap time), each needing at least 3 consecutive identical frames.
4. **Identify the lap.** The OpenF1 session comes from the video title (or `--year/--meeting`, or `--session-key`); the lap is the one whose `lap_duration` equals the video's final time to the millisecond. When two cars set the same time (2024 Canada: Russell and Verstappen, both 1:12.000), the three sector splits read from the video decide.
5. **Stamp official telemetry.** OpenF1 `car_data` for the lap (about 3.7 Hz) is written with `lap_t` and `video_t = lap_start_video_s + lap_t`. These values are official timing, not read from the video; the run says so in `telemetry.source`.

Checks, all of which must pass:

| Check | Pass |
|---|---|
| `timer_rate_error` (clock seconds per video second, minus 1) | within +/-0.002 (no slow motion or speed-up) |
| `timer_consistency` (running reads within -0.04/+0.14 s of the fitted clock) | >= 98% |
| `lap_time_match` (final split = OpenF1 lap_duration, +/-1 ms) | true |
| `sector_match` (three sector splits = OpenF1 sector times, +/-1 ms) | true |
| `split_delay_spread_s` (spread of the delays between the clock's line crossing and each split appearing) | <= 0.05 s |
| `timer_end_gap_s` (OpenF1 lap time minus the last running read) | within +/-0.3 s |

**Alignment: the timer is not enough, the engine sound decides.** The timer gives two readings that disagree: on the 2024 Japanese GP video every split appears 0.243-0.253 s after the running clock says the car crossed the line (lap start 4.440 s by the clock, 4.686 s by the splits). Both are broadcaster graphics, and OpenF1's lap `date_start` and its `car_data` timestamps are further separate systems. So polelap.py stamps telemetry from the clock and writes `alignment.verified: false`, with both timer readings under `alignment.timer`. Tried and rejected as an anchor: median optical-flow magnitude of the scene ahead (correlation with speed about 0 at every offset; camera shake and corner rotation dominate).

**Engine-sound check (`audio_sync.py`).** The engine note comes from the car in the video, and its pitch follows engine speed:

```bash
../.venv/bin/python audio_sync.py data/runs/<run-id>.json --audio <file with the video's audio track>
```

The audio must share the video's timeline: the audio track of the same upload, or the video file with sound. A recording made while playing the video will not do.

1. Decode to 8 kHz mono (ffmpeg); spectrogram with a 0.1 s window and 0.01 s hop, resampled onto 900 log-frequency bins from 150 to 2400 Hz and standardised per frame. On a log axis a change of engine speed shifts the whole harmonic comb sideways by the same amount, whichever harmonics are loud, so no engine order has to be assumed. (A first version that followed single predicted harmonics was confused by the real comb, which is much denser than a V6 firing order suggests, and is not used.)
2. Reference spectrum: 1 s of audio around the steadiest high-rpm stretch of the lap, so a wrong first guess at the offset barely changes it. Each frame's pitch relative to the reference is the shift with the highest cross-correlation (up to +/-300 bins); the weakest 30% of matches are ignored.
3. For each candidate lap start within +/-1 s of the clock's, in 0.01 s steps, compare the log pitch with log OpenF1 `rpm` (samples at 4,000 rpm or more) after removing a constant; the error is the median absolute difference. The same search is repeated on each third of the lap.
4. **Verified** when the thirds agree within 0.10 s and the best error is at most 0.6 x the typical error over the search. The audio's lap start then replaces the timer's (`alignment.basis: "engine audio vs OpenF1 rpm"`, uncertainty = half the spread of the thirds, at least 0.01 s), the telemetry's `video_t` is rewritten from it, and `alignment.audio.agrees_with` names a timer reading within 0.06 s, if any. Otherwise the run stays on the clock and unverified, with the reason recorded.

Synthetic tests: the start is recovered to 0.03 s with a dense comb (8 harmonics) and with heavy noise; pure noise is rejected.

**Result on the 2024 Japanese GP video** (audio track supplied as a local file, 118.828 s against the video's 118.820 s): lap start **4.82 s**; thirds 4.84 / 4.82 / 4.78 s; median rpm mismatch 0.41%; error ratio 0.24. Uncertainty +/-0.03 s. That is 0.38 s after the running clock and 0.13 s after the split graphics, so **neither timer reading lines up with the car's telemetry**; telemetry for this run is placed from 4.82 s. Not separated yet: how much of the 0.38 s is broadcast graphics latency and how much is OpenF1's `date_start` against its own `car_data` clock. Small error sources that remain: audio/video sync in the upload, and MP3 encoder delay (up to about 0.05 s) in the supplied file.

`source.download_audio(url)` fetches an audio track with yt-dlp, but YouTube answered the request for this video with a "confirm you're not a bot" sign-in wall. The pipeline does not pass browser cookies to get past that; the audio has to come as a local file.

**Across the 2024 season** (all 24 videos, audio supplied with each video file): the engine sound verified 16 laps. On those, official car data sits **0.355 s after the on-screen clock on average (sd 0.068 s, range 0.23-0.46 s)**; the split graphics trail the clock by a much steadier 0.22-0.27 s, so the clock-to-car gap is not just graphics delay. The other 8 laps (Saudi Arabia, Australia, Miami, Emilia Romagna, Canada, Azerbaijan, Singapore, Las Vegas) failed the stability rule: their thirds disagreed by 0.12-0.50 s, though most still pointed at +0.26 to +0.46 s. Singapore is the exception, pointing steadily at +0.88 s; it is placed by the estimate and flagged as unexplained.

The measured offset is stored with the timer profile (`clock_offset` in `profiles/f1-yt-pole-lap-2024.json`: mean, sd, n and the laps it came from). Every run is placed one of two ways, and says which:

| `alignment` | Lap start | Uncertainty |
|---|---|---|
| `verified: true`, basis `engine audio vs OpenF1 rpm` | from the engine sound | half the spread of the thirds (0.01-0.05 s) |
| `verified: false`, `estimated: true`, basis `running clock + profile clock_offset` | clock + 0.355 s | +/-0.14 s (2 sd) |

A profile without `clock_offset` (a new season's graphic) falls back to the bare clock with no stated uncertainty until its own offset is measured.

First result (2024 Japanese GP, Verstappen, OpenF1 session 9492, lap 11): splits read 30.777 / 39.850 / 17.570 / 88.197, all equal to OpenF1; clock rate 1.0000, consistency 100%, 717 clean change points (156 rollover frames dropped); 0 Tesseract calls with the reviewed glyph library (19 shapes, one relabelled by hand: an italic 3 Tesseract read as 4); 5,941 frames in 8.4 s including the OpenF1 requests.

### Resolution

The reviewed glyph library holds both 1080p shapes (19, from YouTube's own download of the Japanese GP video) and 720p shapes (70, learned from the 23 other 2024 videos as 720p files at 25 or 50 fps, each checked by eye: 3 relabelled, 18 fragments and dotted blobs from the box's slide-in dropped). Control: the 720p file of the Japanese GP video gives a clock lap start of 4.46 s (1080p: 4.44 s) and an engine-sound lap start of 4.86 s (1080p: 4.82 s), with every check passing. The 720p file's timeline sits 0.02-0.04 s later than YouTube's own copy, probably from re-encoding; that is within the audio check's +/-0.03 s.

### Batches

`batch_polelap.py` runs a list of videos (`manifests/pole-laps-2024.json`: the 24 official 2024 pole-lap videos) one at a time. polelap.py needs only the video: the race comes from the title ("... | 2024 Japanese Grand Prix | ..." matched to OpenF1's meeting names, accents and case ignored) and the driver is the one car whose timed lap in that session equals the video's final time to the millisecond. Runs go to `data/runs/<year>-<race>-pole.json` with a summary in `data/runs/<manifest>-summary.json`.

```bash
# Read the videos from a folder (recommended): any file whose name contains "2024 <Race> Grand Prix"
../.venv/bin/python batch_polelap.py manifests/pole-laps-2024.json --from-dir ~/Downloads/pole-laps-2024 --skip-done
# Or download them (stops at the first sign-in / bot check)
../.venv/bin/python batch_polelap.py manifests/pole-laps-2024.json --skip-done --delete-videos
```

- **Folder mode** matches a file to a race by the race name in the file name; when several files name the same race (a "360 CAM" video next to the pole lap), the one whose name shares the most words with the manifest title wins. It never deletes or changes the files. If the video has sound, or a separate audio file for the same race is in the folder, `audio_sync.py` runs right after, and the summary shows how far the engine sound moved the lap start from the timer clock.
- **Download mode** pauses 8 s between downloads; `--delete-videos` removes each video once its run is written, so disk use stays at one video (about 70 MB). On 2026-11-30 YouTube answered the first download of the batch (Bahrain) with a "confirm you're not a bot" sign-in wall and the batch stopped there, as designed; nothing was downloaded.
- What the site needs per lap is small: the telemetry, the video's URL and the verified lap start, about 10 KB.

### Driver lap pages

`export_lap.py --all --seasons 2026` writes the data behind the driver lap pages (`/f/1/driver/<slug>/laps/<lapId>`) and lap pickers (`/f/1/driver/<slug>/laps`) to `frontend/src/data/generated/laps/`:

- `analyses/<driver slug>.json`: that driver's lap pages, loaded on demand through the generated `index.ts` (so a page never loads every lap);
- `pickers.json`: each driver's picker (featured cards and the lap list), read by `frontend/src/data/lap-analyses.ts`.

Two kinds of lap:

- **Video-synced** (the synced runs in `data/runs/*-pole.json`, 2024): official data placed on the pole-lap video, with the engine-sound or estimated placement.
- **Official timing only** (`--seasons`): every site driver's best non-deleted lap in each completed qualifying session of those seasons, built straight from OpenF1 (car data, positions, laps, race control, tyres, drivers). No video; the lap page says so and the replay runs on the data alone. A lap already exported with its video is not repeated.

Lap ids are `<driver code>-<circuit>-<year>-q` (e.g. `ver-suzuka-2024-q`), with `-l<lap>` added on a clash. Only drivers with a page on the site are exported (slugs parsed from `f1-current-grid.ts` and `series-config.ts`); others, such as a stand-in, are skipped with a log line. Session-level OpenF1 lookups are cached, so each session costs 5 requests plus 2 per driver.

The parts of qualifying come from race control: Q2 starts at the first `SESSION FINISHED` (chequered flag) and Q3 at the second. Start messages are not reliable: red-flag restarts post another `SESSION STARTED`, and Q1's messages can lack `qualifying_phase` (2026 Melbourne).

| Page element | Source |
|---|---|
| Lap and sector times, sector ranks, "fastest in Q3", teammate gap | OpenF1 /laps for every car, **within the same part of qualifying as the lap** (phase from /race_control `SESSION STARTED` with `qualifying_phase`). Sector ranks use each other driver's best sector in that part. A teammate who did not run in that part is compared on his best lap, labelled with its part. |
| Deleted laps | Excluded from every comparison, using the signature pipeline's `deleted_laps` (race-control "TIME ... DELETED" messages, minus reinstated ones). A deleted lap itself is never exported. |
| Conditions | The tyre compound of the lap's stint (OpenF1 /stints): intermediate or wet tyres mean wet. Rain at some point in the session does not. |
| Top speed, average and full throttle, speed/throttle/brake/gear traces, moments (top speed, heaviest braking zone, slowest point) | The run's OpenF1 car_data |
| Racing line (coloured by speed quartile), the moving dot, picker card outlines | OpenF1 /location: official car positions for the lap, turned to the circuit's official map orientation with the MultiViewer circuit API's `rotation` (e.g. Bahrain 92°, Suzuka 49°; the same API the signature pipeline reads corner labels from). Picker cards instead draw the **venues page's own track outline** for the circuit (`venueSlug` -> `VENUE_TRACK_PATHS`, resolved in the picker route), fitted the same way as the venues page (padded, rotated 90° when taller than wide) by `LapCardTrack`, in the team colour with the glow on the line only. A circuit with no venue page (2024: Spielberg) uses the lap's own outline with the same fitting. |
| Team colour | OpenF1 /drivers `team_colour` |
| Video | A link to the YouTube video at the lap start (F1 blocks embedding), with the run's placement (verified or estimated) |
| Narrative | `[NARRATIVE PLACEHOLDER · SEARCH: ...]` until an editorial line is sourced |

Why the per-part comparison: in 2024 Canada qualifying, Q2 was quicker than Q3 (Russell 1:11.742 and Hamilton 1:11.979 in Q2, pole 1:12.000 in Q3), so whole-session comparisons made the pole lap look 0.258 s off the pace.

Distance on the page is integrated from speed (5,752 m on Suzuka 2024, about 1% under the official 5.807 km, because speed is sampled at about 3.7 Hz). The page keeps its original mock layout for laps without the optional fields (the Vettel Suzuka 2009 mock is unchanged); lap comparison is still mock-only and hidden on real laps.

**Local video (personal viewing).** In `npm run dev` only, a real lap's page plays `frontend/public/local-videos/<lapId>.mp4` if it exists (a symlink to a local copy; the folder is git-ignored, so nothing is committed or deployed), and the video drives the replay: play, pause, scrubbing and the moment cards move the video, the dot, the playhead and the readouts together. Production builds and missing files fall back to the YouTube link. `link_local_videos.py --from-dir <folder>` creates the links for every exported lap at once (matching files by race name, as the batch does; the links point at the original files, so the folder must stay where it is). The lap start comes from the run, so the local copy should be the same upload (the 720p copy of the Japanese GP video sits about 0.04 s later than YouTube's own, within the placement uncertainty).

### Corner names on the replay

Each lap carries `cornerMarkers`: when the car passes each official numbered corner, as a percentage of the lap, with a name where one is sourced. Corner numbers and positions come from the MultiViewer circuit file for the session's circuit and year (cached in `data/circuits/`, git-ignored); each corner is matched to the car's nearest position sample, searching forward from the previous corner so crossover circuits cannot jump branches, and left out if the car never passes within 60 m. Names come from `corner_names.json`: 165 turns at 24 circuits, each with its source (formula1.com corner guides, official circuit sites, Wikipedia), researched in December 2026. A turn without a sourced name shows its number only; names that cover several turns (Swimming Pool, Maggotts–Becketts) repeat on each. Madring and the 2026 "Kuala Lumpur" venue have no MultiViewer file yet, so their laps have no markers and the page keeps the sector label. The lap page shows the corner by the dot on the track map from 1 s before the corner to 1.2 s after.

### Demo and embedding

`build_demo.py` bundles the runs into `demo/data.js`; `demo_server.py` serves `demo/` on localhost (with range requests, so the video can seek). The page plays a lap with the official telemetry beside it (lap time, speed, gear, throttle, brake, RPM, DRS) and a speed trace with throttle and brake bands; clicking the trace seeks the video. It is a local viewer for checking runs, not part of the web app.

```bash
../.venv/bin/python build_demo.py --videos-dir <folder with the videos>
python3 demo_server.py        # http://localhost:8765
```

**F1 blocks these videos from being embedded** on other sites: the YouTube player shows "This video contains content from Formula One Management, who has blocked it from display on this website or application" (checked on the Bahrain and Japanese GP videos, 2026-11-30). So the site cannot simply embed the official video next to the data; the demo plays local copies instead, which is fine for review but not something the site can publish. How the site shows these laps (data only, a link out to YouTube, or licensed footage) is an open product decision.

The demo's lap clock is the car-data lap time. F1's on-screen timer runs ahead of it by the measured clock offset (0.23-0.46 s, shown per lap on the page).

Coverage: OpenF1 starts in 2023. Earlier pole-lap videos (the series goes back to at least 2020) would need FastF1 (2018 onwards; the signature pipeline already has `fastf1_source.py`) and a profile for that season's timer graphic.

