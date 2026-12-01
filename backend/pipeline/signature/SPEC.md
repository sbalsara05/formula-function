# Driving Signature Spec (timing pipeline v0.1)

This document defines what the six-axis driving signature measures, which drivers it is compared against, and how raw telemetry becomes a 0-100 score. The pipeline in this folder implements it. Change this file first, then the code.

## Running it

```bash
cd backend/pipeline
python3.13 -m venv .venv && .venv/bin/pip install -r signature/requirements.txt
cd signature
../.venv/bin/python ingest.py --seasons 2018-2026   # resumable; ~25 s per weekend before 2023, ~1 min after
../.venv/bin/python aggregate.py                     # session scores, driver-era scores, comparison groups
../.venv/bin/python export.py                        # writes signatures.json and signature-details.json for the frontend
../.venv/bin/python review.py --drivers leclerc verstappen norris --era 2022-2025
../.venv/bin/python metrics.py                       # optional: recompute measurements offline after a definition change
```

## Data source

The official F1 live-timing feed, from two readers of the same feed:

| Seasons | Reader | Account |
|---|---|---|
| 2023 onwards | **OpenF1 historical API** (`api.openf1.org`, `openf1.py`) | none |
| 2018-2022 | **TracingInsights' public extraction** (`github.com/TracingInsights/<season>`, `tracinginsights_source.py`), produced with FastF1 from the official archive | none |

Per car the feed provides:

- Car data at roughly 3.7 Hz: speed, throttle (0-100), brake (on/off only), gear, RPM, DRS.
- Position data at roughly 3.7 Hz: X/Y/Z on track (decimetres).
- Laps (lap and sector times, pit-out flag), stints (compound, tyre age), race-control messages (flags, safety car, deleted laps).

It does **not** provide steering angle or brake pressure. Sessions used: the main Qualifying and the main Race of each Grand Prix weekend. Sprint sessions are excluded in v0.1.

Both readers answer the same queries inside `ingest.py`, so lap selection, flag periods and metrics are identical. TracingInsights publishes FastF1's merged telemetry (car samples interleaved with interpolated position samples); only the genuine car samples (whole km/h speed, interpolated position) are kept, which reproduces OpenF1's car data with position interpolated onto it. Some of their driver lists omit numbers and names; the car number then comes from the lap table and the names from Jolpica's season driver list.

**Validation.** Four 2023 weekends (Bahrain, Miami, Singapore, Japan) were ingested from both readers (`--source tracinginsights` with `SIGNATURE_DATA_DIR` pointing elsewhere). The qualifying laps selected and their lap times were identical, and the same corners were found. Per-driver session scores correlated at 0.992-1.000 for Braking, Entry Aggression and Throttle Application (brake point differences about 0.3 m against a field spread of about 4 m) and 0.976-1.000 for Consistency and Tyre Management, with clean-lap counts within 3 per race.

**Why not FastF1 directly.** Since FastF1 3.9 (October 2026) the live-timing archive (`livetiming.formula1.com/static`) answers 401 unless FastF1 signs in with an F1 account that has an F1 TV Access subscription or higher. `fastf1_source.py` (`--source fastf1`) supports that route for anyone with an account. It was used to cross-check TracingInsights against the archive itself on 2019 Bahrain (identical qualifying laps and corners, every axis correlating at 0.997-1.000, identical race stints) and 2018 Bahrain qualifying (0.997-1.000). The archive has no lap start dates for the 2018 Bahrain race either; only the TracingInsights reader rebuilds them from the chequered flag, so use that reader for 2018-2022.

**Rate limit.** OpenF1 allows 30 requests per minute. `openf1.py` spaces requests 2.2 s apart and honours `retry-after` on 429. Qualifying telemetry is fetched for all cars at once in windows of at most 5 minutes around the selected laps (about 20 requests per weekend). TracingInsights files are fetched one at a time, 0.25 s apart, from raw.githubusercontent.com: about 100 small files per weekend (session info, drivers, race control, each driver's lap table, and the selected qualifying laps' telemetry), never whole repositories.

**Corner labels** come from the MultiViewer circuit API (the same source FastF1 uses for `get_circuit_info()`), one request per weekend. They are cosmetic; corners fall back to `C1..Cn`.

## Unit of measurement: difference from the same-session field

Every metric is measured against the other cars in the same session. This removes the effect of track, car generation, weather and tyre generation.

- For corner metrics, each corner in each session has its own field median and spread. A driver's value becomes a robust z-score: `(x - field median) / (1.4826 * field MAD)`, clipped to [-3, 3]. If the MAD is zero the standard deviation is used; if that is also zero the z-score is 0.
- For race metrics, each race (and compound) has its own field median and spread, standardised the same way.
- Signs are flipped where needed so that **higher always means "more of the labelled trait"**.

Known limitations:

- "The field" includes cars of different performance. A driver in a dominant car will score higher on car-sensitive metrics (minimum corner speed, braking point). The TEAMMATES comparison is where the car is held constant. A car-adjusted variant is a candidate for v0.2.
- The braking point is not adjusted for approach speed. A driver who exits the previous corner faster arrives quicker and must brake earlier, so Braking measures style more than pace. In the v0.1 review gate, Entry Aggression agreed with the teammate qualifying head-to-head in about 90% of teammate pairs, Braking in about 70%. Normalising the braking point by approach speed is a candidate for v0.2.

## Track coordinate and corners

- **Reference lap:** the fastest valid lap of the session. Its X/Y path, resampled to 1 m spacing, defines a track coordinate `s` in metres.
- **Mapping laps onto the reference:** every sample of every analysed lap is mapped onto the nearest point of the reference line. The search is restricted to +/-150 m of the lap's own scaled distance so crossover circuits (Suzuka) do not jump branches. All brake points and apexes are therefore expressed in the same coordinate for every driver.
- **Corners:** local speed minima on the reference lap with a prominence of at least 25 km/h, at least 100 m apart. Flat-out kinks are not corners for this purpose. Each corner is labelled with the nearest official corner number (within 200 m) from the MultiViewer circuit data when available.
- **Corner window:** from the midpoint to the previous corner's apex (at most 800 m before) to the midpoint to the next corner's apex (at most 800 m after).

## Qualifying laps used for corner metrics

Per driver per session, up to 3 laps that are all of the following:

- within 1% of that driver's best lap in the session, and within 107% of the session's fastest lap (the sporting regulations' own test for a representative qualifying lap; a tighter 105% cut removed the slowest teams from the field, 19 driver-sessions in 2026 alone)
- not deleted by race control (track limits), not a pit-out lap, with a recorded lap time
- not overlapping a red flag or any yellow / double-yellow period (see "Flag periods")
- on a dry compound (SOFT, MEDIUM, HARD); intermediate and wet laps are excluded
- with at least 70% of the expected car-data samples (3.7 per second of lap time) and at least 56% of the expected position samples

A corner needs at least 8 field laps to be scored in that session.

### Flag periods

Parsed from race-control messages.

- **Red flag:** from the red flag until a track-wide green flag or a "SESSION STARTED / RESUMED" message.
- **Safety car / VSC (race only):** from "DEPLOYED" until the safety car comes in (+120 s for the restart lap) or the VSC ends (+20 s).
- **Yellow / double yellow:** from the flag in a marshal sector until that sector is cleared, the whole track is cleared, goes green or red, or the session ends, capped at 10 minutes. There is no public mapping from a car's position to a marshal sector for race laps, so a yellow anywhere excludes every lap that overlaps it. This is conservative: it costs one or two laps per car per incident.

## Per-lap corner measurements

All distances are in the track coordinate `s`.

| Measurement | Definition |
|---|---|
| `apex_s`, `min_speed` | Lowest speed within +/-100 m of the reference apex (narrower if the neighbouring corner is closer). |
| `brake_on_s` | Start of the main braking application before the apex: of the brake-on runs that start inside the corner window, the one with the largest speed drop. The onset is the midpoint between the last brake-off sample and the first brake-on sample. A braking application must last at least two samples or drop speed by 15 km/h. |
| `brake_off_s`, `brake_release_speed` | First brake-off point after `brake_on_s`; speed interpolated at that point. |
| `brake_len_m` | `brake_off_s - brake_on_s`. |
| `apex_to_full_throttle_m` | Distance from `apex_s` to the first sample with throttle >= 98%, searched up to the end of the corner window. Empty if full throttle is never reached. |
| `throttle_lifts` | Number of sample-to-sample throttle drops of 10 points or more between the apex and full throttle. |
| `throttle_travel` | Over the whole corner window: total throttle movement (sum of absolute sample-to-sample changes) divided by twice the window's throttle range, i.e. relative to the one lift and one reapplication the corner needs. 1 is a single clean lift and reapply; higher is more modulation. Empty when the throttle range is under 20 points (flat-out kinks). |
| `throttle_reversals` | Over the corner window: number of direction changes among the throttle steps larger than 5 points (pumping or feathering the throttle). |
| `brake_extra` | Over the corner window: brake applications after the first (re-applications or stabs). |

Braking measurements are only scored at corners where at least half the field's laps brake. Lift-only corners still contribute to minimum speed and throttle.

## Axis definitions (F1)

Each axis is the mean of its component z-scores for a lap-corner, after sign alignment.

| Axis | Components | Higher means |
|---|---|---|
| Braking | `+z(brake_on_s)`, `-z(brake_len_m)` | Brakes later and over a shorter distance than the field |
| Entry Aggression | `+z(brake_release_speed)`, `+z(min_speed)` | Carries more speed off the brake and through the slowest point |
| Throttle Application | `-z(apex_to_full_throttle_m)`, `-z(throttle_lifts)` | Reaches full throttle sooner after the apex, with fewer lifts |
| Consistency | `-z(stint residual spread)` | Smaller lap-to-lap variation within a stint than the field |
| Tyre Management | `-z(degradation slope)` | Loses less lap time per lap of tyre age than the field on the same compound |
| Driving Smoothness | `-z(throttle_travel)`, `-z(throttle_reversals)`, `-z(brake_extra)` | Smoother on the pedals through the corner than the field: less throttle modulation, fewer throttle reversals and fewer extra brake applications. Measured from throttle and brake because no public feed carries steering angle |

### Driver or car? The teammate test

Teammates share a car, so the gap between them on an axis is the driver's part. If an axis measures the driver, that gap should repeat: split each teammate pair's shared sessions into alternate halves and correlate the two halves' gaps (Spearman, 2022-2025, 29-30 team-seasons; "pooled" uses the same pair across every shared race, about 20 each).

| Axis | Teammate gap, same season | Same pair, pooled | Drivers, alternate halves |
|---|---|---|---|
| Braking | 0.79 | 0.76 | 0.90 |
| Entry Aggression | 0.82 | 0.87 | 0.94 |
| Throttle Application | 0.65 | | 0.95 |
| Consistency | 0.06 | 0.29 | 0.65 |
| Tyre Management | 0.15 | 0.26 | 0.39 |
| Driving Smoothness | 0.57 | | 0.91 |

Driving Smoothness in the other eras: 2018-2021 teammates 0.70 (34 team-seasons), drivers 0.95; 2026 teammates 0.83 (8 team-seasons so far), drivers 0.85. From 2026 its throttle parts also carry energy-recovery lifting (teammates 0.40-0.43 on those parts alone); the brake part carries the signal (0.81).

The qualifying axes separate the driver from the car. **Consistency and Tyre Management mostly do not**: a race gives about 2 usable stints and 31 clean laps per driver, the race-to-race variation is 6-8 times the spread between drivers, and what repeats is largely the car, strategy, traffic and team instructions (tyre or fuel saving). Stricter definitions (clean air of 2.5 or 3 s, stints of 10+ laps, a 103% pace cut, same-compound comparisons, combinations) did not improve both tests beyond chance. A teammate-relative ("car-adjusted") score was rejected because the remaining driver signal is mostly noise. Both axes stay on the graph, and the site says they reflect the car and race situation as much as the driver.

**Driving Smoothness** replaces the original Steering Smoothness axis (December 2026). No public feed carries steering angle, so the axis measures smoothness on the pedals, which passes the teammate test in every era (table above). Two steering stand-ins were tested first and rejected: reading the wheel from onboard video (backend/pipeline/cv/spikes; reliable on 1 of 7 laps, the wheel is hidden by hands and helmet at lock) and a racing-line smoothness from car positions (drivers repeat at 0.57 but the teammate gap at -0.02, so it measures the car).

### Race laps for Consistency and Tyre Management

A race lap is clean when it is all of the following:

- not lap 1, not an in-lap or out-lap
- not overlapping a red flag, safety car, virtual safety car or yellow / double-yellow period
- on a dry compound
- at least 1.5 s behind the car ahead on the same lap when crossing the line (no traffic or DRS trains). The gap comes from the cars' line-crossing times (lap start + lap time), the same for every source; the leader counts as clear air, and the rare lap with no crossing time is kept. OpenF1's separate interval feed agrees to a median 0.03 s but is missing on 20-40 laps per race, so it is not used
- within 107% of the median of that driver's stint

Stint measurements:

- **Fuel correction:** `lap time - 0.055 s * (laps remaining in the race)`. It cancels in field comparisons but keeps the absolute degradation numbers honest.
- **Residual spread (Consistency):** fit a straight line of corrected lap time against tyre age within the stint, then take the robust spread of the residuals (1.4826 * MAD). Requires at least 6 clean laps in the stint.
- **Degradation slope (Tyre Management):** the slope of that same line in seconds per lap. Requires at least 8 clean laps. Compared with stints on the same compound in the same race when at least 4 such stints exist, otherwise with all stints in the race.

## Regulation eras

These are separate from the storytelling eras in `frontend/src/data/f1-eras.ts`.

| Era id | Seasons | Label |
|---|---|---|
| `2018-2021` | 2018-2021 | Late hybrid |
| `2022-2025` | 2022-2025 | Ground effect |
| `2026-` | 2026 onwards | Active aero |

Signatures are computed per driver per era. The driver page shows the driver's most recent era that has at least one scored axis.

Each era in `eras.py` also carries `rules` (what defines the era's car regulations) and an optional `caveat`, shown in the driver page's "How is this calculated?" panel and on the full metrics page. Sources: formula1.com regulation explainers (the 2022 car; the 2026 rule changes and power units) and the F1 2026 terminology update (corp.formula1.com). The 2026 caveat matters for reading the axes: energy recovery (lifting before braking, harvesting at full throttle) shows up in throttle and braking traces. The exported era carries the seasons it actually covers.

## From measurements to a 0-100 score

1. **Per driver per session:** mean of the lap-corner axis z-scores (qualifying axes) or the stint z-scores weighted by clean laps (race axes). The sample count is kept.
2. **Per driver per era:** weighted mean of the session values, weighted by sample count.
3. **Minimum samples:** an axis is scored only if the driver-era has at least 5 sessions and 150 lap-corners (qualifying axes), or at least 5 races and 8 stints (race axes). Otherwise it is `null`.
4. **Scale:** the 0-100 value is the mid-rank percentile of the driver-era score among all driver-eras in the dataset with a score on that axis: `100 * (rank - 0.5) / N`, rounded.
5. **Confidence:** resample the driver's sessions with replacement 400 times, recompute the driver-era score, and convert each replicate to a percentile against the same reference set.
   - `uncertaintyEnvelope` is the 95th percentile of those replicates per axis.
   - `confidenceScore` is the mean over scored axes of `1 - (p95 - p5) / 100`, clamped to [0, 1].
6. **`sampleSize`:** the number of distinct laps actually used (qualifying laps plus clean race laps).

## Comparison groups (the four buttons)

Each group is a polygon of mean percentiles over its members, per axis.

| Button | Members |
|---|---|
| ERA AVG | Every driver-era in the same regulation era |
| TEAMMATES | Drivers who shared a team with the subject in that era, weighted by sessions shared |
| CHAMPIONS | Driver-eras of world champions in the eras they won titles (from final Jolpica standings of completed seasons) |
| ALL-TIME | Every driver-era in the dataset (2018 onwards until the vision pipeline extends it back) |

Because every measurement is relative to the field, ERA AVG and ALL-TIME sit near 50 on every axis: a "typical driver" reference ring. TEAMMATES and CHAMPIONS are where the comparison shape moves.

## Outputs

- `data/raw/<season>/` (gitignored): per-session raw measurements, so scoring can change without re-downloading.
- `data/coverage.json` (gitignored): sessions expected, loaded, failed, and laps total vs usable.
- `data/driver_coverage.csv` (gitignored): per driver-era, sessions and samples per axis and how many axes are scored.
- `frontend/src/data/generated/signatures.json`: one `DrivingSignature` per driver-era, plus era and comparison metadata (driver page).
- `frontend/src/data/generated/signature-details.json`: the full metrics page (`/f/1/driver/<slug>/signature`). Per driver-era: axis percentiles, 90% ranges, rank within the era, raw differences from the field, teammate head-to-heads and axis differences, and a weekend-by-weekend log. Shared: the era table, the methodology thresholds (read from the pipeline constants, so the page never disagrees with the code), season coverage and the champions list. Server-only on the frontend.

## Out of scope for v0.1

- Steering angle itself (no public feed carries it; see "Driver or car?").
- Seasons before 2018, F2 and F3 (no public telemetry; vision pipeline).
- Sprint sessions.
- F2/F3 axis sets (Race Craft, Quali Pace, Wheel-to-Wheel, First-Lap Aggression).
