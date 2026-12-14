"""The local DuckDB warehouse: schema plus idempotent writers."""
from __future__ import annotations

from datetime import date
from typing import Any

import duckdb
import pyarrow as pa

DAILY_COLS: dict[str, str] = {
    "steps": "INTEGER", "distance_m": "DOUBLE", "floors": "DOUBLE",
    "total_kcal": "DOUBLE", "active_kcal": "DOUBLE",
    "resting_hr": "INTEGER", "min_hr": "INTEGER", "max_hr": "INTEGER",
    "avg_stress": "INTEGER", "max_stress": "INTEGER",
    "bb_high": "INTEGER", "bb_low": "INTEGER", "bb_charged": "INTEGER", "bb_drained": "INTEGER",
    "moderate_min": "INTEGER", "vigorous_min": "INTEGER",
    "sedentary_s": "INTEGER", "active_s": "INTEGER",
    "vo2max": "DOUBLE",
    "hrv_night": "DOUBLE", "hrv_weekly": "DOUBLE",
    "hrv_base_low": "DOUBLE", "hrv_base_high": "DOUBLE", "hrv_status": "VARCHAR",
    "readiness": "INTEGER", "load_acute": "DOUBLE", "load_chronic": "DOUBLE",
    "training_status": "VARCHAR",
}

SLEEP_COLS: dict[str, str] = {
    "start_utc": "TIMESTAMP", "end_utc": "TIMESTAMP",
    "start_local": "TIMESTAMP", "end_local": "TIMESTAMP",
    "total_s": "INTEGER", "deep_s": "INTEGER", "light_s": "INTEGER",
    "rem_s": "INTEGER", "awake_s": "INTEGER", "score": "INTEGER",
    "avg_resp": "DOUBLE", "low_resp": "DOUBLE", "avg_spo2": "DOUBLE",
    "avg_sleep_stress": "DOUBLE", "avg_hrv": "DOUBLE",
}

ACTIVITY_COLS: dict[str, str] = {
    "start_local": "TIMESTAMP", "date": "DATE", "type": "VARCHAR", "name": "VARCHAR",
    "duration_s": "DOUBLE",       # Garmin's timer time (what Connect shows as "Time")
    "moving_s": "DOUBLE",         # time spent moving; absent before about 2017
    "distance_m": "DOUBLE", "elev_gain_m": "DOUBLE",
    "avg_hr": "DOUBLE", "max_hr": "DOUBLE", "kcal": "DOUBLE", "training_load": "DOUBLE",
}

# One row per recorded workout (a FIT activity file). The key is made from the
# start time and the watch, so re-importing the same file replaces it.
WORKOUT_COLS: dict[str, str] = {
    "device": "BIGINT", "device_name": "VARCHAR",
    "start_utc": "TIMESTAMP", "start_local": "TIMESTAMP", "date": "DATE",
    "activity_id": "BIGINT",      # the matching row in activities, when there is one
    "sport": "VARCHAR", "sub_sport": "VARCHAR",
    "timer_s": "DOUBLE", "elapsed_s": "DOUBLE", "distance_m": "DOUBLE",
    "ascent_m": "DOUBLE", "descent_m": "DOUBLE",
    "avg_hr": "DOUBLE", "max_hr": "DOUBLE", "avg_power": "DOUBLE", "norm_power": "DOUBLE",
    "kcal": "DOUBLE", "aerobic_te": "DOUBLE", "anaerobic_te": "DOUBLE", "load": "DOUBLE",
    # seconds in each heart-rate zone as the watch counted them; zone 0 = below zone 1
    "zone0_s": "DOUBLE", "zone1_s": "DOUBLE", "zone2_s": "DOUBLE",
    "zone3_s": "DOUBLE", "zone4_s": "DOUBLE", "zone5_s": "DOUBLE",
    # bpm at which zones 1-5 began on that day, then the maximum heart rate set on
    # the watch, comma separated: "94,112,131,150,168,187"
    "hr_zone_starts": "VARCHAR",
    "points": "INTEGER", "interval_s": "DOUBLE", "has_gps": "BOOLEAN",
}

# The trace: t is seconds since the workout started; speed in m/s; cadence in steps
# a minute on foot and pedal turns a minute on a bike.
POINT_COLS: dict[str, str] = {
    "lat": "DOUBLE", "lon": "DOUBLE", "dist_m": "FLOAT", "speed": "FLOAT", "alt_m": "FLOAT",
    "hr": "SMALLINT", "cadence": "FLOAT", "power": "SMALLINT", "temp_c": "FLOAT",
}

LAP_COLS: dict[str, str] = {
    "start_s": "INTEGER", "timer_s": "DOUBLE", "elapsed_s": "DOUBLE", "distance_m": "DOUBLE",
    "avg_hr": "DOUBLE", "max_hr": "DOUBLE", "avg_speed": "DOUBLE",
    "ascent_m": "DOUBLE", "descent_m": "DOUBLE", "avg_power": "DOUBLE", "cadence": "DOUBLE",
}

_ARROW = {"INTEGER": pa.int32(), "DOUBLE": pa.float64(), "VARCHAR": pa.string(),
          "TIMESTAMP": pa.timestamp("us"), "DATE": pa.date32(), "BIGINT": pa.int64(),
          "BOOLEAN": pa.bool_()}


def _ddl(name: str, key: str, key_type: str, cols: dict[str, str]) -> str:
    body = ", ".join(f"{c} {t}" for c, t in cols.items())
    return f"CREATE TABLE IF NOT EXISTS {name} ({key} {key_type} PRIMARY KEY, {body})"


def connect(path) -> duckdb.DuckDBPyConnection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(_ddl("daily", "date", "DATE", DAILY_COLS))
    con.execute(_ddl("sleep", "date", "DATE", SLEEP_COLS))
    con.execute(_ddl("activities", "activity_id", "BIGINT", ACTIVITY_COLS))
    con.execute(_ddl("workouts", "workout_id", "BIGINT", WORKOUT_COLS))
    # a warehouse made by an earlier version gains any columns added since
    for name, cols in (("daily", DAILY_COLS), ("sleep", SLEEP_COLS), ("activities", ACTIVITY_COLS),
                       ("workouts", WORKOUT_COLS)):
        for c, t in cols.items():
            con.execute(f"ALTER TABLE {name} ADD COLUMN IF NOT EXISTS {c} {t}")
    con.execute("""CREATE TABLE IF NOT EXISTS intraday (
        date DATE, metric VARCHAR, ts_utc TIMESTAMP, ts_local TIMESTAMP, value DOUBLE)""")
    con.execute("""CREATE TABLE IF NOT EXISTS sleep_stages (
        date DATE, start_utc TIMESTAMP, end_utc TIMESTAMP,
        start_local TIMESTAMP, end_local TIMESTAMP, stage VARCHAR)""")
    con.execute("CREATE TABLE IF NOT EXISTS workout_points (workout_id BIGINT, t INTEGER, "
                + ", ".join(f"{c} {t}" for c, t in POINT_COLS.items()) + ")")
    con.execute("CREATE TABLE IF NOT EXISTS workout_laps (workout_id BIGINT, lap INTEGER, "
                + ", ".join(f"{c} {t}" for c, t in LAP_COLS.items()) + ")")
    return con


def _table(rows: list[dict], key: str, key_type: str, cols: dict[str, str]) -> pa.Table:
    schema = pa.schema([(key, _ARROW[key_type])] + [(c, _ARROW[t]) for c, t in cols.items()])
    data = {f.name: [r.get(f.name) for r in rows] for f in schema}
    return pa.table(data, schema=schema)


def upsert(con, name: str, key: str, key_type: str, cols: dict[str, str],
           rows: dict[Any, dict]) -> int:
    """Insert rows; on an existing key, new non-null values win, nulls never erase."""
    if not rows:
        return 0
    new_rows = _table(list(rows.values()), key, key_type, cols)  # noqa: F841 (used by SQL)
    sets = ", ".join(f"{c} = COALESCE(EXCLUDED.{c}, {name}.{c})" for c in cols)
    names = ", ".join([key, *cols])
    con.execute(f"INSERT INTO {name} ({names}) SELECT {names} FROM new_rows "
                f"ON CONFLICT ({key}) DO UPDATE SET {sets}")
    return len(rows)


def upsert_daily(con, rows: dict[date, dict]) -> int:
    return upsert(con, "daily", "date", "DATE", DAILY_COLS, rows)


def upsert_sleep(con, rows: dict[date, dict]) -> int:
    return upsert(con, "sleep", "date", "DATE", SLEEP_COLS, rows)


def upsert_activities(con, rows: dict[int, dict]) -> int:
    return upsert(con, "activities", "activity_id", "BIGINT", ACTIVITY_COLS, rows)


def replace_intraday(con, points: dict[tuple, tuple]) -> int:
    """points: (date, metric, ts_utc) -> (ts_local, value). Replaces whole day+metric."""
    if not points:
        return 0
    keys = list(points)
    new_points = pa.table({  # noqa: F841
        "date": pa.array([k[0] for k in keys], pa.date32()),
        "metric": pa.array([k[1] for k in keys], pa.string()),
        "ts_utc": pa.array([k[2] for k in keys], pa.timestamp("us")),
        "ts_local": pa.array([points[k][0] for k in keys], pa.timestamp("us")),
        "value": pa.array([points[k][1] for k in keys], pa.float64()),
    })
    con.execute("DELETE FROM intraday WHERE (date, metric) IN "
                "(SELECT DISTINCT date, metric FROM new_points)")
    con.execute("INSERT INTO intraday SELECT * FROM new_points")
    return len(keys)


def replace_stages(con, stages: list[tuple]) -> int:
    if not stages:
        return 0
    cols = ["date", "start_utc", "end_utc", "start_local", "end_local", "stage"]
    types = [pa.date32()] + [pa.timestamp("us")] * 4 + [pa.string()]
    new_stages = pa.table({c: pa.array([s[i] for s in stages], t)  # noqa: F841
                           for i, (c, t) in enumerate(zip(cols, types))})
    con.execute("DELETE FROM sleep_stages WHERE date IN (SELECT DISTINCT date FROM new_stages)")
    con.execute("INSERT INTO sleep_stages SELECT * FROM new_stages")
    return len(stages)
