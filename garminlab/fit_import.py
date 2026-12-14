"""Load minute-level history from the FIT files in Garmin's export into the warehouse.

The export's JSON gives one row per day. Its nested `UploadedFiles` zips hold what
the watch actually logged, and this module reads four kinds of them (see
`fit_decode`): monitoring files (heart rate, stress, Body Battery, breathing,
steps), nightly sleep files (stages), nightly HRV files (5-minute readings and
the summary Garmin shows as HRV status) and workout recordings, which `workouts`
stores as a trace, laps and a summary for each.

Checked against the JSON of one real export, on about 1,280 days from 2023 on: the
daily heart-rate high and low are identical on 99% of days, Body Battery high on
98% and low on 93%, average stress within 2 on all but five days, daily steps
identical on 95% (within 2% on 99%), and sleep-stage totals within a minute on 99%
of nights. Before 2022, from an older watch: heart-rate high identical on 96% of
days, steps within 2% on 90%.

How readings become rows:
- A day is the local calendar day of the reading, using the file's own UTC offset
  when it differs from the home timezone (travel), as `util.LocalClock` does.
- Steps are logged as a running total per watch and activity type. The count for
  a 15-minute bin is the rise since the previous reading; a fall in the total, or
  a new local day, starts the count again. Quarter hours in which the watch was
  logging but no steps were taken are written as 0, as Garmin Connect reports them.
- Files overlap at their edges, and two watches can be worn at once: the same
  moment is stored once (step counts: the larger, not the sum).
- HRV readings belong to the night that ended on the day of the last reading.

Like a sync, an import replaces each day and series it touches, so it can be
re-run on the same or a newer export.
"""
from __future__ import annotations

import io
import time
import zipfile
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Callable, Iterator

import pyarrow as pa

from . import fit_decode as fd
from . import store, workouts
from .config import Settings

POINT_METRICS = ("hr", "stress", "body_battery", "respiration")
EARLIEST = 1230768000          # 2009-01-01; readings outside [this, tomorrow] are clock faults

FINAL_SQL = """
CREATE OR REPLACE TEMP TABLE fit_new AS
WITH p AS (    -- one value per series and moment
    SELECT metric, ts, min(off) AS off, avg(value) AS value, max(night) AS night
    FROM fit_points WHERE ts BETWEEN {lo} AND {hi} GROUP BY metric, ts
), r AS (      -- step readings: a running total per watch and activity type
    SELECT device, kind, ts, min(off) AS off, max(total) AS total
    FROM fit_steps WHERE ts BETWEEN {lo} AND {hi} GROUP BY device, kind, ts
), d AS (
    SELECT *, CAST(make_timestamp((ts - 1 + off) * 1000000) AS DATE) AS day FROM r
), w AS (
    SELECT *, lag(total) OVER seq AS prev, lag(day) OVER seq AS prev_day
    FROM d WINDOW seq AS (PARTITION BY device, kind ORDER BY ts)
), b AS (      -- the rise since the previous reading, in 15-minute bins
    SELECT device, (ts - 1) // 900 * 900 AS bin, min(off) AS off,
           sum(CASE WHEN prev IS NULL OR total < prev OR day <> prev_day
                    THEN total ELSE total - prev END) AS n
    FROM w GROUP BY device, bin
), s AS (      -- two watches at once: the larger count, not the sum
    SELECT bin, min(off) AS off, max(n) AS n FROM b GROUP BY bin
), span AS (   -- the stretch of each local day in which a watch was logging
    SELECT day, min(ts) // 900 * 900 AS lo, max(ts) // 900 * 900 AS hi, min(off) AS off
    FROM (SELECT CAST(make_timestamp((ts + off) * 1000000) AS DATE) AS day, ts, off
          FROM p WHERE night IS NULL
          UNION ALL
          SELECT CAST(make_timestamp((bin + off) * 1000000) AS DATE), bin, off FROM s)
    GROUP BY day
), g AS (      -- every quarter hour of that stretch, so the quiet ones read 0
    SELECT bin, min(off) AS off
    FROM (SELECT unnest(range(lo, hi + 900, 900)) AS bin, off FROM span) GROUP BY bin
), steps AS (
    SELECT COALESCE(s.bin, g.bin) AS ts, COALESCE(s.off, g.off) AS off, COALESCE(s.n, 0) AS value
    FROM g FULL JOIN s USING (bin)
)
SELECT COALESCE(night, CAST(make_timestamp((ts + off) * 1000000) AS DATE)) AS date, metric,
       make_timestamp(ts * 1000000) AS ts_utc,
       make_timestamp((ts + off) * 1000000) AS ts_local, value
FROM p
UNION ALL
SELECT CAST(make_timestamp((ts + off) * 1000000) AS DATE), 'steps',
       make_timestamp(ts * 1000000), make_timestamp((ts + off) * 1000000), value
FROM steps
"""


# ------------------------------------------------------------------ finding files
def walk(source: Path) -> Iterator[tuple[str, bytes, Callable[[], bytes]]]:
    """(name, first bytes, reader) for every FIT file in a zip or folder, looking
    inside nested zips, which is where the export keeps them."""

    def from_zip(z: zipfile.ZipFile):
        for info in z.infolist():
            low = info.filename.lower()
            if low.endswith(".fit"):
                with z.open(info) as f:
                    head = f.read(512)
                yield info.filename, head, (lambda z=z, info=info: z.read(info))
            elif low.endswith(".zip"):
                try:
                    inner = zipfile.ZipFile(io.BytesIO(z.read(info)))
                except zipfile.BadZipFile:
                    continue
                yield from from_zip(inner)

    if source.is_dir():
        for path in sorted(source.rglob("*")):
            low = path.suffix.lower()
            if low == ".fit":
                with path.open("rb") as f:
                    head = f.read(512)
                yield str(path.relative_to(source)), head, path.read_bytes
            elif low == ".zip":
                try:
                    with zipfile.ZipFile(path) as z:
                        yield from from_zip(z)
                except zipfile.BadZipFile:
                    continue
        return
    with zipfile.ZipFile(source) as z:
        yield from from_zip(z)


def census(source: Path) -> Counter:
    """How many FIT files of each kind the archive holds ('other' = not read here)."""
    kinds: Counter = Counter()
    for _name, head, _read in walk(source):
        kinds[fd.KINDS.get((fd.peek(head) or {}).get("type"), "other")] += 1
    return kinds


def jobs(source: Path) -> Iterator[tuple[str, bytes]]:
    for name, head, read in walk(source):
        if (fd.peek(head) or {}).get("type") in fd.KINDS:
            yield name, read()


# ------------------------------------------------------------------------ loading
class Loader:
    """Collects decoded files, then writes them to the warehouse in one go."""

    def __init__(self, con, tz_name: str):
        self.con, self.tz = con, tz_name
        con.execute("CREATE OR REPLACE TEMP TABLE fit_points "
                    "(metric VARCHAR, ts BIGINT, off INTEGER, value DOUBLE, night DATE)")
        con.execute("CREATE OR REPLACE TEMP TABLE fit_steps "
                    "(device BIGINT, kind INTEGER, ts BIGINT, off INTEGER, total DOUBLE)")
        self._points: list[tuple] = []
        self._steps: list[tuple] = []
        self.nights: list[dict] = []                 # one per sleep file
        self.hrv: dict = {}                          # night -> (file created, summary)
        self.files: Counter = Counter()
        self.errors: list[tuple[str, str]] = []
        self.latest = int(time.time()) + 86400
        self.workouts = workouts.Loader(con, tz_name, EARLIEST, self.latest)

    def _local(self, ts: list[int], offset: int | None) -> list[int]:
        return fd.local_offsets(ts, self.tz, offset)

    def add(self, r: dict) -> None:
        if r.get("error"):
            self.errors.append((r.get("name", "?"), r["error"]))
            return
        kind = r.get("kind")
        if kind is None:
            return
        self.files[kind] += 1
        offset = r.get("offset")
        if kind == "monitoring":
            for metric in POINT_METRICS:
                rows = r.get(metric) or []
                offs = self._local([t for t, _ in rows], offset)
                self._points.extend((metric, t, o, v, None) for (t, v), o in zip(rows, offs))
            rows = r.get("steps") or []
            offs = self._local([t for t, _, _ in rows], offset)
            self._steps.extend((r.get("device") or 0, k, t, o, total)
                               for (t, k, total), o in zip(rows, offs))
        elif kind == "hrv":
            rows = r.get("hrv") or []
            offs = self._local([t for t, _ in rows], offset)
            night = None
            if rows:
                night = fd.as_utc(rows[-1][0] + offs[-1]).date()
            elif r.get("created"):
                night = fd.as_utc(r["created"] + self._local([r["created"]], offset)[0]).date()
            self._points.extend(("hrv", t, o, v, night) for (t, v), o in zip(rows, offs))
            summary = {k: v for k, v in (r.get("summary") or {}).items() if v is not None}
            if night and summary.get("hrv_night") is not None:
                seen = self.hrv.get(night)
                if seen is None or (r.get("created") or 0) >= seen[0]:
                    self.hrv[night] = (r.get("created") or 0, summary)
        elif kind == "workout":
            self.workouts.add(r)
        elif kind == "sleep":
            stages = r.get("stages") or []
            if not stages:
                return
            offs = self._local([a for a, _, _ in stages] + [stages[-1][1]], offset)
            self.nights.append({
                "date": fd.as_utc(stages[-1][1] + offs[-1]).date(),
                "created": r.get("created") or 0, "start": stages[0][0], "stop": stages[-1][1],
                "stages": [(a, b, a + o, b + o, s) for (a, b, s), o in zip(stages, offs)]})
        if len(self._points) > 400_000:
            self._flush()

    def _flush(self) -> None:
        for table, rows, names in (("fit_points", self._points, ("metric", "ts", "off", "value", "night")),
                                   ("fit_steps", self._steps, ("device", "kind", "ts", "off", "total"))):
            if rows:
                types = {"night": pa.date32()}
                staged = pa.table({n: pa.array([row[i] for row in rows], types.get(n))  # noqa: F841
                                   for i, n in enumerate(names)})
                self.con.execute(f"INSERT INTO {table} SELECT * FROM staged")
        self._points, self._steps = [], []

    def _stage_rows(self) -> list[tuple]:
        """Stage segments, one sleep file per stretch of night. Garmin writes a
        second, longer file when you fall asleep again; the later file wins."""
        out = []
        by_date: dict = {}
        for night in self.nights:
            by_date.setdefault(night["date"], []).append(night)
        for day, files in by_date.items():
            kept: list[dict] = []
            for f in sorted(files, key=lambda f: (f["created"], f["stop"] - f["start"]), reverse=True):
                if all(f["stop"] <= k["start"] or f["start"] >= k["stop"] for k in kept):
                    kept.append(f)
            for f in kept:
                out.extend((day, fd.as_utc(a), fd.as_utc(b), fd.as_utc(la), fd.as_utc(lb), stage)
                           for a, b, la, lb, stage in f["stages"])
        return out

    def finish(self) -> dict:
        self._flush()
        con = self.con
        con.execute(FINAL_SQL.format(lo=EARLIEST, hi=self.latest))
        con.execute("DELETE FROM intraday WHERE (date, metric) IN "
                    "(SELECT DISTINCT date, metric FROM fit_new)")
        con.execute("INSERT INTO intraday SELECT date, metric, ts_utc, ts_local, value FROM fit_new")
        series = {m: (n, days, str(lo), str(hi)) for m, n, days, lo, hi in con.execute(
            "SELECT metric, count(*), count(DISTINCT date), min(date), max(date) "
            "FROM fit_new GROUP BY metric ORDER BY metric").fetchall()}
        stages = self._stage_rows()
        store.replace_stages(con, stages)
        store.upsert_daily(con, {d: {"date": d, **summary} for d, (_, summary) in self.hrv.items()})
        con.execute("DROP TABLE fit_new; DROP TABLE fit_points; DROP TABLE fit_steps")
        return {"files": dict(self.files), "errors": self.errors, "series": series,
                "sleep nights": len({s[0] for s in stages}), "hrv nights": len(self.hrv),
                "workouts": self.workouts.finish()}


def run(cfg: Settings, source: Path, workers: int | None = None,
        say: Callable[[str], None] = print) -> dict:
    """Read every monitoring, sleep, HRV and workout file in the export into the warehouse.

    workers=0 decodes in this process (for tests); otherwise one per CPU core.
    """
    try:
        import garmin_fit_sdk  # noqa: F401
    except ImportError:
        raise SystemExit("Reading FIT files needs Garmin's decoder: pip install garmin-fit-sdk")
    con = store.connect(cfg.warehouse)
    loader = Loader(con, cfg.timezone)
    n = 0

    def take(results) -> None:
        nonlocal n
        for result in results:
            loader.add(result)
            n += 1
            if n % 4000 == 0:
                say(f"  {n} FIT files read")

    if workers == 0:
        take(map(fd.decode, jobs(source)))
    else:
        with Pool(workers) as pool:
            take(pool.imap_unordered(fd.decode, jobs(source), chunksize=32))
    report = loader.finish()
    con.close()
    return report
