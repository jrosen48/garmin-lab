"""Two running-fitness measures from workout traces, computed on every publish.

  Heart rate at a set pace   the idea of Vesterinen et al., J Strength Cond Res
                             28(4):902-908 (2014): relate heart rate to running
                             speed in ordinary continuous runs, so fitness can
                             be followed without a laboratory test
  Drift in long efforts      "decoupling" of heart rate from pace: Smyth et al.,
                             Sports Medicine 52:2283-2295 (2022), and the
                             first-half / second-half form coaches use (Friel)
  Hill adjustment            Minetti et al., J Appl Physiol 93:1039-1046 (2002)

Neither measure is the published index. What is done here, and why:

- Only minutes of actual running count. A recording filed as a run also holds
  walking, standing and sometimes a ride home, so each recording is cut into
  clock minutes and a minute is kept when the watch logged through it, speed was
  1.9 to 7 m/s, cadence averaged 140 steps a minute or more, and it was not in
  the first five minutes (heart rate is still catching up). In one real export
  that keeps a quarter of the minutes in "running" recordings.
- Speed is made flat-equivalent, by a hill cost fitted to the person. Minetti's
  polynomial gives the energy cost of running on a gradient (taken here over
  three minutes, to steady a noisy altitude trace). Applied in full it
  over-corrects real runs: in one export, drift computed on plain speed tracked
  how much more uphill the second half was (r = +0.70), and with the full
  textbook cost it tracked the opposite (r = -0.67). So each minute's speed is
  multiplied by cost ** share, where the share (0 to 1) is fitted per watch from
  that watch's own runs: across runs, how much speed per heartbeat changes from
  the first half to the second when the hill cost does. It came to 0.22 for a
  watch with GPS altitude and 0.47 for one with a barometer, and left r = +0.14.
- Heart rate at a set pace. For a run with ten or more kept minutes:
  mean heart rate + slope x (reference speed - mean flat-equivalent speed).
  The reference is the person's own median running speed, rounded to 5 s/km.
  The slope (bpm per m/s) is fitted to the person's own runs: how mean heart
  rate differs between faster and slower runs of the same calendar quarter,
  pooled over all quarters. Vesterinen's index instead scales by resting and
  maximal heart rate and peak speed, which need a laboratory test. Runs more
  than 25% off the reference pace are left out, so the adjustment stays small
  (a median of 3 bpm in that export).
- Drift. For a run with 30 or more kept minutes that make up 85% of the stretch
  they span: (E1 - E2) / E1 x 100, where E is flat-equivalent speed divided by
  heart rate over the first and second half of those minutes. Positive means
  heart rate rose for the same effort. Smyth et al. index marathons to their
  5-10 km segment; halves suit runs of ordinary length.
- A run whose heart rate over the kept minutes averages under 100 bpm is left
  out of both: at these speeds that is the watch losing the pulse.

What these numbers cannot separate from fitness: weather, a change of watch
(optical sensors differ, and in that export the level shifts by several bpm
where the watch changes), surface, fatigue and illness. Wrist heart rate can
also lock onto cadence. As a rough outside check, monthly heart rate at the set
pace and Garmin's own VO2 max estimate move in opposite directions there, as
they should (Spearman -0.49 over 63 months), but only weakly within one watch's
years. Read trends over months, and compare like with like.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pyarrow as pa

WARM_UP_MIN = 5            # minutes at the start of a recording that never count
MIN_SPEED, MAX_SPEED = 1.9, 7.0      # m/s; slower is walking, faster is not on foot
MIN_CADENCE = 140          # steps a minute
MIN_RUN_HR = 100           # bpm; a lower average over running minutes is a misread
MIN_MINUTES = 10           # kept minutes a run needs for heart rate at a set pace
PACE_BAND = 0.25           # runs further than this from the reference pace are left out
DRIFT_MINUTES = 30         # kept minutes a run needs for drift
DRIFT_COVER = 0.85         # share of the stretch from first to last kept minute
SLOPE_BLOCK_RUNS = 8       # runs a calendar quarter needs to inform the slope
SLOPE_RUNS = 30            # runs needed in such quarters before a slope is trusted
HILL_RUNS = 30             # runs a watch needs before its own hill share is fitted
HILL_SHARE = 0.4           # used when there are too few runs to fit one at all

BINS_SQL = """
WITH runs AS (
    SELECT w.workout_id FROM workouts w LEFT JOIN activities a USING (activity_id)
    WHERE w.sport = 'running' AND (a.type IS NULL OR a.type LIKE '%running%')
)
SELECT p.workout_id, CAST(p.t // 60 AS DOUBLE) AS minute, CAST(count(*) AS DOUBLE) AS n,
       CAST(max(p.t) - min(p.t) AS DOUBLE) AS span,
       CAST(avg(p.hr) AS DOUBLE) AS hr, CAST(avg(p.cadence) AS DOUBLE) AS cadence,
       CAST(min(p.dist_m) AS DOUBLE) AS dist_first, CAST(max(p.dist_m) AS DOUBLE) AS dist_last,
       CAST(arg_min(p.alt_m, p.t) AS DOUBLE) AS alt_first, CAST(arg_max(p.alt_m, p.t) AS DOUBLE) AS alt_last
FROM workout_points p JOIN runs USING (workout_id)
GROUP BY p.workout_id, p.t // 60
ORDER BY p.workout_id, minute
"""

TABLE = ("workout_id BIGINT, run_min INTEGER, run_speed DOUBLE, run_hr DOUBLE, "
         "hr_at_pace DOUBLE, drift_pct DOUBLE")


def hill_cost(grade) -> np.ndarray:
    """Log of the energy cost of running on a gradient relative to level ground
    (Minetti et al. 2002, their fifth-order fit for running; 3.6 J/kg/m on the
    level). 0 where the gradient is unknown."""
    g = np.clip(np.asarray(grade, dtype=float), -0.3, 0.3)
    cost = 155.4 * g**5 - 30.4 * g**4 - 43.3 * g**3 + 46.3 * g**2 + 19.5 * g + 3.6
    return np.where(np.isfinite(g), np.log(cost / 3.6), 0.0)


def halves(values) -> tuple[np.ndarray, np.ndarray]:
    values = np.asarray(values, dtype=float)
    return values[:len(values) // 2], values[len(values) // 2:]


def continuous(minute, need: int) -> bool:
    """Enough kept minutes, with few breaks between the first and the last."""
    return len(minute) >= need and len(minute) / (minute.max() - minute.min() + 1) >= DRIFT_COVER


def hill_share(effort_change, hill_change) -> float | None:
    """The share of the textbook hill cost that shows up in heart rate, 0 to 1.

    One point per run: the log change in speed per heartbeat from the first half
    to the second, against the change in mean log hill cost. If the textbook
    cost held in full, speed per beat would fall by exactly the rise in cost
    (share 1). None with fewer than HILL_RUNS runs or no hills to learn from.
    """
    y, x = np.asarray(effort_change, dtype=float), np.asarray(hill_change, dtype=float)
    if len(x) < HILL_RUNS or np.ptp(x) == 0:
        return None
    x0 = x - x.mean()
    return float(np.clip(-(x0 * (y - y.mean())).sum() / (x0 * x0).sum(), 0.0, 1.0))


def drift_pct(minute, speed, hr) -> float | None:
    """Fall in speed per heartbeat from the first half of a run's kept minutes to
    the second, in percent. None unless the run is long and continuous enough."""
    minute, speed, hr = (np.asarray(v, dtype=float) for v in (minute, speed, hr))
    if not continuous(minute, DRIFT_MINUTES):
        return None
    (s1, s2), (h1, h2) = halves(speed), halves(hr)
    first, second = s1.mean() / h1.mean(), s2.mean() / h2.mean()
    return float((first - second) / first * 100)


def pace_slope(dates: list[date], speeds, hrs) -> float | None:
    """bpm per m/s: how mean heart rate differs between faster and slower runs of
    the same calendar quarter, pooled over quarters. None without enough runs, or
    if the person's runs show no rise of heart rate with speed."""
    speeds, hrs = np.asarray(speeds, dtype=float), np.asarray(hrs, dtype=float)
    quarter = np.array([d.year * 4 + (d.month - 1) // 3 for d in dates])
    num = den = 0.0
    used = 0
    for q in np.unique(quarter):
        k = quarter == q
        if k.sum() < SLOPE_BLOCK_RUNS:
            continue
        s, h = speeds[k] - speeds[k].mean(), hrs[k] - hrs[k].mean()
        num += float((s * h).sum())
        den += float((s * s).sum())
        used += int(k.sum())
    if used < SLOPE_RUNS or den <= 0:
        return None
    slope = num / den
    return slope if 0 < slope < 60 else None


def running_minutes(b: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """From minute bins sorted by workout and minute: which minutes count as
    running, each minute's speed in m/s, and its log hill cost."""
    wid, minute = b["workout_id"], b["minute"]
    with np.errstate(divide="ignore", invalid="ignore"):
        speed = (b["dist_last"] - b["dist_first"]) / b["span"]
    # gradient over the minute before to the minute after, where those were logged
    after_prev = np.r_[False, (wid[1:] == wid[:-1]) & (minute[1:] - minute[:-1] == 1)]
    before_next = np.r_[after_prev[1:], False]
    alt_a = np.where(after_prev, np.r_[np.nan, b["alt_first"][:-1]], b["alt_first"])
    alt_b = np.where(before_next, np.r_[b["alt_last"][1:], np.nan], b["alt_last"])
    dist_a = np.where(after_prev, np.r_[np.nan, b["dist_first"][:-1]], b["dist_first"])
    dist_b = np.where(before_next, np.r_[b["dist_last"][1:], np.nan], b["dist_last"])
    run = dist_b - dist_a
    with np.errstate(divide="ignore", invalid="ignore"):
        grade = np.where(run > 30, (alt_b - alt_a) / run, np.nan)
    keep = ((b["span"] >= 45) & (b["n"] >= 4) & np.isfinite(b["hr"])
            & (speed >= MIN_SPEED) & (speed <= MAX_SPEED)
            & (b["cadence"] >= MIN_CADENCE) & (minute >= WARM_UP_MIN))
    return keep, speed, hill_cost(grade)


def compute(con) -> dict:
    """Fill `workout_fitness` (one row per run that qualifies for either measure)
    and return what the app needs to label them."""
    con.execute(f"CREATE OR REPLACE TABLE workout_fitness ({TABLE})")
    bins = con.sql(BINS_SQL).to_arrow_table()
    if bins.num_rows == 0:
        return {}
    b = {name: bins.column(name).to_numpy() for name in bins.column_names}
    keep, speed, cost = running_minutes(b)
    about = {w: (d, name or "?") for w, d, name in
             con.execute("SELECT workout_id, date, device_name FROM workouts").fetchall()}

    runs = []                                       # one per run with enough running minutes
    index = np.flatnonzero(keep)
    for ix in np.split(index, np.flatnonzero(np.diff(b["workout_id"][index])) + 1):
        if len(ix) < MIN_MINUTES or b["hr"][ix].mean() < MIN_RUN_HR:
            continue
        wid = int(b["workout_id"][ix[0]])
        runs.append({"workout_id": wid, "date": about[wid][0], "watch": about[wid][1],
                     "minute": b["minute"][ix], "speed": speed[ix], "hr": b["hr"][ix], "cost": cost[ix]})
    if not runs:
        return {}

    # How much of the textbook hill cost each watch's runs show, from halves of runs.
    points: dict[str, list[tuple[float, float]]] = {}
    for r in runs:
        if continuous(r["minute"], MIN_MINUTES):
            (s1, s2), (h1, h2), (c1, c2) = halves(r["speed"]), halves(r["hr"]), halves(r["cost"])
            point = (float(np.log((s2.mean() / h2.mean()) / (s1.mean() / h1.mean()))),
                     float(c2.mean() - c1.mean()))
            points.setdefault(r["watch"], []).append(point)
            points.setdefault("", []).append(point)
    share = {watch: hill_share(*zip(*pts)) for watch, pts in points.items()}
    overall = share.get("")
    if overall is None:
        overall = HILL_SHARE

    for r in runs:
        k = share.get(r["watch"])
        r["flat"] = r["speed"] * np.exp((overall if k is None else k) * r["cost"])
        r["run_min"], r["run_speed"], r["run_hr"] = len(r["flat"]), float(r["flat"].mean()), float(r["hr"].mean())
        r["drift_pct"] = drift_pct(r["minute"], r["flat"], r["hr"])

    typical = float(np.median(np.concatenate([r["flat"] for r in runs])))
    pace_s = int(round(1000 / typical / 5) * 5)     # the reference pace, to the nearest 5 s/km
    ref = 1000 / pace_s
    slope = pace_slope([r["date"] for r in runs], [r["run_speed"] for r in runs],
                       [r["run_hr"] for r in runs])
    for r in runs:
        near = abs(r["run_speed"] / ref - 1) <= PACE_BAND
        r["hr_at_pace"] = r["run_hr"] + slope * (ref - r["run_speed"]) if slope and near else None

    cols = ["workout_id", "run_min", "run_speed", "run_hr", "hr_at_pace", "drift_pct"]
    types = [pa.int64(), pa.int32()] + [pa.float64()] * 4
    staged = pa.table({c: pa.array([r[c] for r in runs], t) for c, t in zip(cols, types)})  # noqa: F841
    con.execute("INSERT INTO workout_fitness SELECT * FROM staged")
    return {"ref_pace_s": pace_s, "slope_bpm_per_ms": round(slope, 1) if slope else None,
            "hill_share": {watch or "all watches": round(overall if k is None else k, 2)
                           for watch, k in sorted(share.items())},
            "runs": len(runs),
            "runs_with_hr_at_pace": sum(r["hr_at_pace"] is not None for r in runs),
            "runs_with_drift": sum(r["drift_pct"] is not None for r in runs)}
