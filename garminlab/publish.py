"""Write the app's Parquet files from the warehouse.

The Shiny app only ever reads these files; it never touches the raw downloads,
the warehouse, or your Garmin login.
"""
from __future__ import annotations

import json
from datetime import datetime

from . import fitness, research, store, workouts
from .config import Settings

DAILY_SQL = """
WITH spine AS (
    SELECT date FROM daily UNION SELECT date FROM sleep
    UNION SELECT date FROM activities WHERE date IS NOT NULL
    UNION SELECT date FROM workouts
), zone AS (
    -- minutes in the watch's heart-rate zones, over the day's recorded workouts
    SELECT date, sum(zone1_s + zone2_s + zone3_s) / 60.0 AS zone_easy_min,
           sum(zone4_s + zone5_s) / 60.0 AS zone_hard_min
    FROM workouts w
    WHERE zone0_s IS NOT NULL AND NOT EXISTS (
        -- two watches on the same outing: count the longer recording only
        SELECT 1 FROM workouts o
        WHERE o.zone0_s IS NOT NULL AND o.workout_id <> w.workout_id
          AND o.start_utc < w.start_utc + to_seconds(w.elapsed_s)
          AND w.start_utc < o.start_utc + to_seconds(o.elapsed_s)
          AND (o.timer_s > w.timer_s OR (o.timer_s = w.timer_s AND o.workout_id > w.workout_id)))
    GROUP BY date
), fit AS (
    -- running fitness from the traces (see fitness.py); a day's runs weighted by their length
    SELECT w.date,
           sum(f.hr_at_pace * f.run_min) / sum(CASE WHEN f.hr_at_pace IS NOT NULL THEN f.run_min END)
               AS run_hr_at_pace,
           avg(f.drift_pct) AS run_drift_pct
    FROM workout_fitness f JOIN workouts w USING (workout_id) GROUP BY w.date
), act AS (
    SELECT date, count(*) AS activity_n, sum(duration_s) / 3600.0 AS activity_h,
           -- moving time; an activity without one (older devices) counts its full time
           CASE WHEN count(moving_s) > 0
                THEN sum(COALESCE(moving_s, duration_s)) / 3600.0 END AS activity_moving_h,
           sum(distance_m) / 1000.0 AS activity_km, sum(elev_gain_m) AS activity_gain_m,
           sum(training_load) AS activity_load
    FROM activities WHERE date IS NOT NULL GROUP BY date
)
SELECT x.date,
       d.steps, d.distance_m / 1000.0 AS distance_km, d.floors, d.total_kcal, d.active_kcal,
       d.resting_hr, d.min_hr, d.max_hr, d.avg_stress, d.max_stress,
       d.bb_high, d.bb_low, d.bb_charged, d.bb_drained,
       d.moderate_min + 2 * d.vigorous_min AS intensity_min,
       d.vo2max, COALESCE(d.hrv_night, s.avg_hrv) AS hrv_night, d.hrv_weekly,
       d.hrv_base_low, d.hrv_base_high, d.hrv_status,
       d.readiness, d.load_acute, d.load_chronic, d.training_status,
       s.total_s / 3600.0 AS sleep_h, s.deep_s / 3600.0 AS deep_h, s.light_s / 3600.0 AS light_h,
       s.rem_s / 3600.0 AS rem_h, s.awake_s / 3600.0 AS awake_h, s.score AS sleep_score,
       date_diff('second', CAST(s.date AS TIMESTAMP), s.start_local) / 3600.0 AS bed_h,
       date_diff('second', CAST(s.date AS TIMESTAMP), s.end_local) / 3600.0 AS wake_h,
       s.start_local AS sleep_start, s.end_local AS sleep_end,
       s.avg_resp AS sleep_resp, s.avg_spo2 AS sleep_spo2, s.avg_sleep_stress AS sleep_stress,
       a.activity_n, a.activity_h, a.activity_moving_h, a.activity_km, a.activity_gain_m, a.activity_load,
       z.zone_easy_min, z.zone_hard_min, f.run_hr_at_pace, f.run_drift_pct,
       r.* EXCLUDE (date)
FROM spine x
LEFT JOIN daily d USING (date)
LEFT JOIN sleep s USING (date)
LEFT JOIN act a USING (date)
LEFT JOIN zone z USING (date)
LEFT JOIN fit f USING (date)
LEFT JOIN research r USING (date)
ORDER BY x.date
"""

TABLES = {
    "daily": DAILY_SQL,
    "intraday": """SELECT date, metric, ts_local AS ts, value
                   FROM intraday ORDER BY date, metric, ts_local""",
    "sleep_stages": """SELECT date, start_local AS start_ts, end_local AS end_ts, stage
                       FROM sleep_stages ORDER BY date, start_local""",
    # one row per local hour: the mean of each series (steps: the total)
    "hourly": """SELECT CAST(ts_local AS DATE) AS date, hour(ts_local) AS hour, metric,
                        CASE WHEN metric = 'steps' THEN sum(value) ELSE avg(value) END AS value,
                        min(value) AS low, max(value) AS high, count(*) AS n
                 FROM intraday WHERE metric <> 'hrv'
                 GROUP BY 1, 2, 3 ORDER BY date, metric, hour""",
    "activities": "SELECT * FROM activities ORDER BY start_local",
    # Recorded workouts. `id` is a small number the app uses in place of the
    # warehouse key; `type` and `name` come from the paired activity when there is one.
    "workouts": """SELECT i.id, w.* EXCLUDE (workout_id, device, start_utc, activity_id),
                          a.type, a.name, f.run_min, f.hr_at_pace, f.drift_pct
                   FROM workouts w JOIN workout_ids i USING (workout_id)
                   LEFT JOIN activities a USING (activity_id)
                   LEFT JOIN workout_fitness f USING (workout_id) ORDER BY i.id""",
    "workout_points": """SELECT i.id, p.* EXCLUDE (workout_id)
                         FROM workout_points p JOIN workout_ids i USING (workout_id)
                         ORDER BY i.id, p.t""",
    "workout_laps": """SELECT i.id, l.* EXCLUDE (workout_id)
                       FROM workout_laps l JOIN workout_ids i USING (workout_id)
                       ORDER BY i.id, l.lap""",
    "signals": "SELECT * FROM signals ORDER BY series, date",
    "episodes": "SELECT * FROM episodes ORDER BY series, start_date",
    "events": "SELECT * FROM events ORDER BY date, series",
}


def run(cfg: Settings) -> dict:
    cfg.app_data.mkdir(parents=True, exist_ok=True)
    con = store.connect(cfg.warehouse)
    derived = research.compute(cfg, con)
    workouts.match(con)             # activities may have arrived since the recordings did
    running = fitness.compute(con)
    con.execute("""CREATE OR REPLACE TEMP TABLE workout_ids AS
                   SELECT workout_id, CAST(row_number() OVER (ORDER BY start_utc, workout_id) AS INTEGER) AS id
                   FROM workouts""")
    counts = {}
    for name, sql in TABLES.items():
        out = cfg.app_data / f"{name}.parquet"
        con.execute(f"COPY ({sql}) TO '{out.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
        counts[name] = con.execute(
            f"SELECT count(*) FROM read_parquet('{out.as_posix()}')").fetchone()[0]
    span = con.execute("SELECT min(date), max(date) FROM daily").fetchone()
    minute_span = con.execute("SELECT min(date), max(date) FROM intraday").fetchone()
    con.close()
    meta = {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "demo": cfg.demo,
        "timezone": cfg.timezone,
        "daily_from": str(span[0]) if span[0] else None,
        "daily_to": str(span[1]) if span[1] else None,
        "minute_from": str(minute_span[0]) if minute_span[0] else None,
        "minute_to": str(minute_span[1]) if minute_span[1] else None,
        "rows": counts,
        "research": derived,
        "fitness": running,
    }
    (cfg.app_data / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta
