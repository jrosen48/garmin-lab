# Garmin Lab

A personal pipeline that pulls your Garmin data into a local database, and a Shiny
app that runs on your own computer and shows it at the resolution Garmin records it: every 2-minute heart-rate
reading, 3-minute stress and Body Battery, 15-minute steps, 5-minute overnight HRV,
sleep stages to the minute, every reading of every recorded workout, and years of
daily history.

```
Garmin export zip ──► import-export ─┐   (day-level JSON; minute-level and workout FIT files)
                                     ├─► data/warehouse.duckdb ─► publish ─► app/data/*.parquet ─► Shiny app (local)
Garmin Connect ──► sync / backfill ──┘   (optional: the days since your last export)
                   (raw JSON kept in data/raw/)
```

## Status: what has and has not been tested

- **Export import (Python): run against one real export archive** (December 2026, 12
  years of history) and adjusted to what it held: several records per day in the
  readiness, training-load and training-status files, VO2 max split across two file
  families, and dates given as either text or epoch milliseconds.
- **Minute-level FIT import (Python): run against the same archive** (12,796 monitoring,
  sleep and HRV files, read in about 17 seconds) and checked against the archive's own
  daily JSON: heart-rate high and low identical on 99% of days from 2023 on, Body
  Battery high on 98%, daily steps identical on 95% and within 2% on 99%, sleep-stage
  totals within a minute on 99% of nights. Two things in it are inferred, not
  documented by Garmin: Body Battery is an unnamed field of the stress record, and a
  sleep-stage record marks the end of a stage. Both are confirmed by those checks.
- **Workout import (Python): run against the same archive** (2,854 recordings from six
  watches, 2014 to 2026, 5.4 million readings; the whole import now takes about a
  minute). Every file decodes, and 2,853 pair with an activity in the JSON, where
  distance is within 1 m on 99.7%, timer time within 1 s on 99.8% and average heart
  rate within 1 bpm on 99.8%. One thing is inferred: each heart-rate zone boundary in
  a recording is the first heart rate of the next zone. Recounting 1,111 one-second
  traces that way puts 99.9% of the time in the zone the watch put it in.
- **Garmin Connect sync (Python): tested end to end on simulated data** shaped like
  Garmin's responses, including a simulated rate-limit stop and resume. It has **not**
  been run against a real Garmin account. The API field names come from the
  `garminconnect` library's own models. Expect a field or two to need adjusting on first
  contact. Raw responses are always kept, so a parser fix never requires re-downloading.
- **Research measures: unit-tested** against hand-worked cases (alert rules, regularity
  index, rhythm fits), and the alert logic follows the authors' published reference code
  as read, not as run side by side.
- **Running fitness measures (Python): run on the same archive** (546 runs with enough
  running minutes; heart rate at a set pace for 543, drift for 46). Unit-tested on
  made-up runs with known answers. On the real runs, the hill correction was checked by
  asking whether drift still follows the hills: the correlation between drift and how
  much more uphill the second half was is +0.70 with no correction, -0.67 with the
  full published running cost, and +0.14 with the share fitted here. The measures have
  not been checked against a lab test. Against Garmin's own VO2 max, monthly, the
  heart rate at a set pace has a rank correlation of -0.49 over 63 months, and much
  weaker within one watch's years.
- **App (R Shiny): run on real data**, day-level, minute-level and workouts; every page
  opens and draws without errors.

## Setup (once)

```bash
python3 -m venv .venv && source .venv/bin/activate     # Python 3.12 or newer
pip install -r requirements.txt
cp config.example.toml config.toml                     # set your home timezone
```

```r
install.packages(c("shiny", "bslib", "plotly", "DBI", "duckdb", "jsonlite"))
```

The repository holds no data. To look at the app before importing your own, build a
simulated person first:

```bash
python -m garminlab demo # writes simulated data to demo/ and app/data/
Rscript run_app.R        # opens http://127.0.0.1:4321 in your browser; Ctrl-C to stop
```

The demo has day-level and minute-level data but no workout recordings, so the Workout
page stays empty until you import an export of your own.

## 1. History from Garmin's official export

Request it at garmin.com → Account → Data Management → Export Your Data. Garmin emails
a link, usually within a couple of days.

```bash
python -m garminlab inspect ~/Downloads/garmin-export.zip          # what is in it
python -m garminlab inspect ~/Downloads/garmin-export.zip --keys   # with field names
python -m garminlab import-export ~/Downloads/garmin-export.zip
```

This loads three things, in about a minute:

- **Day-level history for all your years**, from the export's JSON: daily summaries,
  sleep totals and scores, VO2 max, training load, readiness and status, activity
  summaries.
- **Minute-level history**, from the FIT files in the export's nested
  `UploadedFiles` zips, which are the watch's own logs: heart rate every 1 to 2
  minutes, stress, Body Battery and breathing rate every minute, steps per 15 minutes,
  sleep stages, and 5-minute overnight HRV with Garmin's nightly HRV status. How far
  back each goes depends on the watches you have owned.
- **Workout recordings**, from the same zips: for every recorded activity, the trace
  (position, distance, speed, elevation, heart rate, cadence, power, temperature, each
  second or every few seconds as the watch logged it), the laps, and the time in
  heart-rate zones as the watch counted it. Each recording is paired with its activity
  in the JSON, which supplies the name and Garmin's activity type.

If `import-export` reports "nothing parsed" for a file type, send the `inspect --keys`
output and the parser can be matched to your archive's layout. `--no-fit` skips the FIT
files, workouts included. Workouts recorded since the export are not fetched by `sync`:
they arrive with the next export.

Importing again, from the same or a newer export, replaces the days it covers.

## 2. Optional: the days since your last export, from Garmin Connect

The export already holds your minute-level history. This step is only for keeping
current between exports without requesting a new one.

```bash
python -m garminlab sync                                  # new days since last run
python -m garminlab backfill --from 2026-01-01            # minute-level history
python -m garminlab backfill --from 2024-01-01 --to 2025-12-31
python -m garminlab status
```

The first run asks for your Garmin email, password and MFA code, then stores login
tokens in `~/.garminconnect`. Your password is never written to disk by this project.

`backfill` makes 6 requests per day of history, about one per second, newest days first.
A year is roughly 2,200 requests (about 50 minutes). It is safe to stop at any point and
re-run: days already downloaded are skipped. If Garmin answers with a rate limit, the run
stops cleanly; wait a few hours and run the same command again.

This step uses `garminconnect`, an unofficial library that signs in the way Garmin's
phone app does. Garmin does not support it and has broken it before (March 2026). When
that happens, `pip install --upgrade garminconnect` is usually the fix once the library
catches up. Nothing already downloaded is affected.

## 3. The app

| Page | What it shows |
|---|---|
| Day | Heart rate, stress, Body Battery, steps and breathing for one day on a shared clock, with sleep stages along the top |
| Night | Hypnogram, 5-minute HRV, heart rate, stress and breathing for one night |
| Workout | One recorded workout: heart rate, speed, elevation, cadence and power along time or distance; the route on a plain kilometre grid (no map is fetched); time in heart-rate zones; laps; for runs, heart rate at your usual pace and drift |
| Trends | Any daily measure with a 7/28/90-day rolling mean, as a timeline or year over year |
| Rhythms | Hour-of-day by day heat map of any series; bedtime-to-wake bars for each night |
| Relationships | Any daily measure against any other, same day or lagged by one or two days |
| Illness watch | Published night-time heart-rate alert rules, deviation scores, and a check against illnesses you log |
| HRV balance | 7-day HRV against your own normal range |

## Research-based measures

Computed in `garminlab/research.py` on every publish. Each function's docstring names
its source and says where this implementation departs from it.

| Measure | Source | What it is here |
|---|---|---|
| NightSignal illness alert | Alavi et al., *Nature Medicine* 2022 | Red alert after two nights in a row at 4+ bpm above your baseline; yellow at 3+. Run on Garmin's resting heart rate (all years) and on overnight heart rate, 00:00 to 07:00 while not stepping (days with minute-level data) |
| Deviation scores | after Mishra et al. 2020; Natarajan et al. 2020 | Robust z-scores of resting heart rate, sleep breathing rate and HRV against your previous 28 days, and their average |
| HRV normal range | Plews et al.; Vesterinen et al. 2016 | 7-day mean of log HRV against baseline mean plus or minus 0.5 SD; 7-day CV |
| Sleep Regularity Index | Phillips et al. 2017; Windred et al. 2024 | Chance of being in the same sleep/wake state 24 hours apart, over 7 nights |
| Social jet lag | Wittmann et al. 2006 | Weekend minus weekday mid-sleep, over 28 days |
| Interdaily stability, intradaily variability | Van Someren et al. 1999 | From hourly steps over 7 days |
| Heart-rate rhythm | cosinor rhythmometry | Daily 24-hour level, amplitude and hour of peak |
| Heart rate per step | Chen et al., *JAHA* 2025 | Mean heart rate divided by steps, over 28 days, times 1,000 |

All except the alert itself also appear in Trends and Relationships.

Two more come from the workout recordings, computed in `garminlab/fitness.py` for runs
only. Both use "running minutes": minutes after the first five where the watch logged
throughout, speed was between 1.9 and 7 m/s and cadence was at least 140 steps a
minute. About a quarter of the minutes in recordings labelled running pass, because
many of those recordings include walking.

| Measure | Source | What it is here |
|---|---|---|
| Running heart rate at your usual pace | after Vesterinen et al., *J Strength Cond Res* 2014 | Each run's mean heart rate, moved to one reference pace (your median running pace, rounded to 5 s/km) along a slope fitted across your own runs within each calendar quarter. Runs more than 25% off the reference pace, or with a mean heart rate under 100 bpm, are left out. Lower means fitter |
| Drift in long runs | after Smyth et al., *Sports Medicine* 2022 | Speed per heartbeat in the second half of a run against the first, as a percentage, for runs with 30 or more running minutes covering at least 85% of their span. Positive means the heart rate rose for the same effort |
| Hill correction used by both | Minetti et al., *J Appl Physiol* 2002 | Speed is converted to a flat-ground equivalent with the published cost of running on a slope, applied at a share fitted separately for each watch |

Both appear on the Workout page for a run that qualifies, and in Trends and
Relationships as daily values. Read them with these limits in mind:

- **A change of watch shifts the heart rate at a set pace.** Each watch has its own
  optical sensor and its own way of measuring climb, and the hill share fitted here
  differs a lot between a watch that takes altitude from GPS and one with a barometer.
  Compare within one watch's years before reading a change across them as fitness.
- The published hill cost, applied in full, over-corrected on this data: drift then ran
  opposite to the hills. The fitted share removes most of that, not all.
- Heat, sleep, illness and caffeine all move heart rate at a set pace. Neither measure
  adjusts for temperature.
- Drift needs a long, steady run, so it exists for few runs. The published study
  measured it in marathons, against the 5 to 10 km stretch; halves of an ordinary run
  are the form coaches use, and the 5% line often quoted for it is a coaching
  convention, not a tested threshold.
- The slope that moves a run to the reference pace is one number for all years. A run
  far from the reference pace carries more of that assumption.

Read all of these as research measures, not medical ones:

- The alert is a screening heuristic. In its own study it caught 80% of COVID-19 cases at
  or before symptoms, and it also fired for alcohol, hard training, travel, poor sleep
  and vaccination. Garmin watches were excluded from that study's analysis for lack of cases.
- The published baseline uses every night so far; over years that cannot follow fitness
  or season, so the default here is the trailing 90 nights (`nightsignal_window` in
  `config.toml`; 0 restores the published rule).
- The combined deviation index is this project's own summary and has not been validated.
- The mortality and disease associations behind sleep regularity and heart rate per step
  come from large cohorts. They describe groups, not what a change in your own number means.

**Checking the alerts against your own history.** Create `data/events.csv`:

```
date,label
2025-02-25,Flu
2026-11-04,COVID
```

then run `python -m garminlab publish`. The Illness watch page shows, for each illness,
whether an alert fired within 7 days and how many days ahead of the date you logged.

## 4. Everything stays on this computer

Nothing is published anywhere. The app is served at `127.0.0.1`, which only this
computer can reach, and it reads the Parquet files in `app/data/`. Your raw downloads
and the database live in `data/`. The only network traffic is the sync talking to Garmin.

After an import or a sync, `app/data/` holds your real data, not the demo, and after an
import that includes the GPS routes of your workouts, which show where you live and
commute. `.gitignore` keeps `data/`, `app/data/` and `config.toml` out of git, so a
fork or a pull request cannot carry them by accident. Do not share those folders any
other way either.

## 5. Keeping it current

```bash
./update.sh              # fetch new days, rebuild app/data
Rscript run_app.R        # start (or restart) the app
```

The app loads its data when it starts, so restart it after an update. To update
automatically, schedule `update.sh`, for example at 6:40 each morning with cron:

```
40 6 * * * cd /path/to/garmin-lab && ./update.sh >> data/sync.log 2>&1
```

## Layout

```
garminlab/        pipeline package (python -m garminlab ...)
  sync.py           Garmin Connect -> data/raw -> warehouse
  parse_api.py      one small parser per API response
  export_import.py  official export zip (day-level JSON) -> warehouse
  fit_import.py     official export zip (FIT files) -> warehouse
  fit_decode.py     reads one monitoring, sleep, HRV or workout FIT file
  workouts.py       workout recordings -> warehouse, paired with activities
  research.py       research-derived measures (illness alerts, HRV range, sleep regularity ...)
  fitness.py        running fitness from workout traces (heart rate at a set pace, drift)
  publish.py        warehouse -> app/data/*.parquet
  demo.py           simulated data for trying things out
app/              the Shiny app (app.R, helpers.R, sql/, data/)
data/             raw cache + warehouse.duckdb (created on first run; not for sharing)
tests/            python -m pytest tests -q
```

Times: Garmin reports UTC. The pipeline converts to local wall-clock time using your
home timezone, and uses Garmin's own per-day offset on days when it differs (travel).

`python -m garminlab transform --all` rebuilds the warehouse from `data/raw/` at any time.

## License

MIT. See [LICENSE](LICENSE). This project is not affiliated with or endorsed by Garmin.
