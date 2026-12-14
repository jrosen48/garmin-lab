"""Recorded workouts: from decoded FIT activity files to the warehouse.

Each activity recording in the export becomes one row in `workouts` (the watch's
own summary), its laps in `workout_laps`, and its trace in `workout_points`:
position, distance, speed, elevation, heart rate, cadence, power and temperature
at every moment the watch logged, which is each second or every few seconds
depending on the watch's recording setting.

The export's JSON lists the same activities under Garmin's activity id, but the
FIT files do not carry that id. `match` pairs them: a workout and an activity are
the same if they start within two minutes of each other on the local clock, or,
failing that (travel, where the two clocks can disagree), within 14 hours with
the same timer time and distance.

Checked against the JSON of one real export, 2,854 recordings from six watches
(2014 to 2026): every file decodes, and 2,853 pair with an activity (2,834 of
them start in the same second). On those pairs the recording's distance is within
1 m of the activity's on 99.7%, its timer time within 1 s on 99.8%, and its
average heart rate within 1 bpm on 99.8%. Climb agrees less often (within 1 m on
78%): the JSON holds Garmin Connect's figure, which is not always the watch's.
Within a recording, the trace's last distance is within 1% of the summary's on
99.9%, its highest heart rate within 1 bpm on 98.5%, and the plain mean of its
heart-rate readings within 2 bpm of the summary's average on 86% (the plain mean
is not weighted for uneven sampling or pauses, so it need not be equal).

Like the rest of an import, a workout is replaced when its file is read again.
"""
from __future__ import annotations

import numpy as np
import pyarrow as pa

from . import fit_decode as fd
from . import store

WHOLE = {"SMALLINT": pa.int16(), "FLOAT": pa.float32(), "DOUBLE": pa.float64()}

MATCH_SQL = """
CREATE OR REPLACE TEMP TABLE workout_match AS
WITH c AS (
    SELECT w.workout_id, a.activity_id,
           abs(date_diff('second', w.start_local, a.start_local)) AS gap
    FROM workouts w JOIN activities a
      ON a.start_local BETWEEN w.start_local - INTERVAL 14 HOUR AND w.start_local + INTERVAL 14 HOUR
    WHERE abs(date_diff('second', w.start_local, a.start_local)) <= 120
       OR (abs(w.timer_s - a.duration_s) < 2
           AND abs(COALESCE(w.distance_m, 0) - COALESCE(a.distance_m, 0)) < 5)
), r AS (
    SELECT *, row_number() OVER (PARTITION BY workout_id ORDER BY gap, activity_id) AS for_workout,
              row_number() OVER (PARTITION BY activity_id ORDER BY gap, workout_id) AS for_activity
    FROM c
)
SELECT workout_id, activity_id FROM r WHERE for_workout = 1 AND for_activity = 1
"""


def workout_id(start: int, device: int) -> int:
    """A stable key for a recording: its start second and the watch's serial."""
    return (start << 20) | (device & 0xFFFFF)


def match(con) -> int:
    """Pair every workout with its row in `activities`. Returns how many paired."""
    con.execute(MATCH_SQL)
    con.execute("UPDATE workouts SET activity_id = NULL WHERE activity_id IS NOT NULL")
    con.execute("UPDATE workouts SET activity_id = m.activity_id FROM workout_match m "
                "WHERE workouts.workout_id = m.workout_id")
    n = con.execute("SELECT count(*) FROM workout_match").fetchone()[0]
    con.execute("DROP TABLE workout_match")
    return n


class Loader:
    """Collects decoded workout files, then writes them in one go."""

    def __init__(self, con, tz_name: str, earliest: int, latest: int):
        self.con, self.tz = con, tz_name
        self.earliest, self.latest = earliest, latest      # starts outside are clock faults
        con.execute("CREATE OR REPLACE TEMP TABLE new_points AS SELECT * FROM workout_points LIMIT 0")
        self.rows: dict[int, dict] = {}
        self.laps: list[tuple] = []
        self._chunks: list[pa.Table] = []
        self._pending = 0
        self.points = 0

    def add(self, r: dict) -> None:
        start = r.get("start")
        if start is None or not self.earliest <= start <= self.latest:
            return
        device = r.get("device") or 0
        wid = workout_id(start, device)
        if wid in self.rows:                               # the same recording twice
            return
        offset = fd.local_offsets([start], self.tz, r.get("offset"))[0]
        local = fd.as_utc(start + offset)
        self.rows[wid] = {"workout_id": wid, "device": device, "device_name": r.get("device_name"),
                          "start_utc": fd.as_utc(start), "start_local": local,
                          "date": local.date(), **r["summary"]}
        self.laps.extend((wid, i + 1, *(lap.get(c) for c in store.LAP_COLS))
                         for i, lap in enumerate(r.get("laps") or []))
        p = r["points"]
        n = len(p["t"])
        if n == 0:
            return
        cols = {"workout_id": pa.array(np.full(n, wid, dtype=np.int64)),
                "t": pa.array(p["t"].astype(np.int32))}
        for c, kind in store.POINT_COLS.items():
            values = np.rint(p[c]) if kind == "SMALLINT" else p[c]
            cols[c] = pa.array(values, from_pandas=True).cast(WHOLE[kind], safe=False)   # NaN -> null
        self._chunks.append(pa.table(cols))
        self._pending += n
        self.points += n
        if self._pending > 500_000:
            self._flush()

    def _flush(self) -> None:
        if self._chunks:
            staged = pa.concat_tables(self._chunks)  # noqa: F841 (read by DuckDB)
            self.con.execute("INSERT INTO new_points SELECT * FROM staged")
        self._chunks, self._pending = [], 0

    def finish(self) -> dict:
        self._flush()
        con = self.con
        if self.rows:
            new_ids = pa.table({"workout_id": pa.array(list(self.rows), pa.int64())})  # noqa: F841
            for table in ("workout_points", "workout_laps", "workouts"):
                con.execute(f"DELETE FROM {table} WHERE workout_id IN (SELECT workout_id FROM new_ids)")
            con.execute("INSERT INTO workout_points SELECT * FROM new_points ORDER BY workout_id, t")
            names = ["workout_id", "lap", *store.LAP_COLS]
            types = [pa.int64(), pa.int32(), pa.int32()] + [pa.float64()] * (len(store.LAP_COLS) - 1)
            new_laps = pa.table({c: pa.array([lap[i] for lap in self.laps], t)  # noqa: F841
                                 for i, (c, t) in enumerate(zip(names, types))})
            con.execute("INSERT INTO workout_laps SELECT * FROM new_laps")
            new_rows = store._table(list(self.rows.values()), "workout_id", "BIGINT",  # noqa: F841
                                    store.WORKOUT_COLS)
            cols = ", ".join(["workout_id", *store.WORKOUT_COLS])
            con.execute(f"INSERT INTO workouts ({cols}) SELECT {cols} FROM new_rows")
        con.execute("DROP TABLE new_points")
        matched = match(con)
        span = con.execute("SELECT min(date), max(date) FROM workouts").fetchone()
        return {"workouts": len(self.rows), "points": self.points, "laps": len(self.laps),
                "matched": matched,
                "activities": con.execute("SELECT count(*) FROM activities").fetchone()[0],
                "first": str(span[0]) if span[0] else None, "last": str(span[1]) if span[1] else None}
