"""Research-derived measures, computed from the warehouse on every publish.

Each block names the paper it follows and says where this implementation departs
from it. None of this is a medical device: the illness alerts are a published
screening heuristic with a known false-alarm rate, not a diagnosis.

  NightSignal        Alavi et al., Nature Medicine 28:175-184 (2022)
  Robust deviations  after Mishra et al., Nature Biomedical Engineering (2020) and
                     Natarajan et al., npj Digital Medicine (2020)
  HRV normal range   Plews et al. (2012-14); Vesterinen et al., Med Sci Sports Exerc (2016)
  Sleep regularity   Phillips et al. (2017); Windred et al., Sleep (2024)
  Social jet lag     Wittmann et al. (2006)
  IS / IV            Van Someren et al. (1999)
  Cosinor            standard single-component cosinor rhythmometry
  Heart rate / step  Chen et al., Journal of the American Heart Association (2025)
"""
from __future__ import annotations

import csv
import math
from datetime import date, datetime, timedelta
from statistics import mean, median, pstdev

import numpy as np
import pyarrow as pa

from .config import Settings

YELLOW, RED = 3, 4          # bpm above baseline (NightSignal)
MIN_BASELINE_NIGHTS = 7     # the paper reports baselines settle after about a week


# ------------------------------------------------------------------ NightSignal
def nightsignal(values: list[float | None], window: int = 90) -> list[dict]:
    """NightSignal on one value per consecutive calendar night (None = missing).

    As published: baseline = median of nightly values up to and including tonight;
    a night is "elevated" at >= baseline + 3 bpm and "high" at >= baseline + 4;
    two consecutive high nights give a red alert, two consecutive elevated nights
    a yellow one; a single missing night is filled with the mean of its neighbours;
    values and medians are truncated to whole bpm, as in the reference code.

    Departure: the paper's baseline uses every night so far, over a study of under
    a year. Over many years that cannot follow fitness or seasonal drift, so the
    baseline here is the median of the trailing `window` nights. window=0 restores
    the published all-history baseline.
    """
    n = len(values)
    v = list(values)
    for i in range(1, n - 1):
        if v[i] is None and values[i - 1] is not None and values[i + 1] is not None:
            v[i] = (values[i - 1] + values[i + 1]) / 2
    out: list[dict] = []
    high = [False] * n
    elevated = [False] * n
    for i in range(n):
        row = {"value": values[i], "baseline": None, "delta": None, "level": None}
        if v[i] is not None:
            lo = 0 if window <= 0 else max(0, i - window + 1)
            hist = [x for x in v[lo:i + 1] if x is not None]
            if len(hist) >= MIN_BASELINE_NIGHTS:
                base = int(median(hist))
                row["baseline"], row["delta"] = base, int(v[i]) - base
                high[i] = int(v[i]) >= base + RED
                elevated[i] = int(v[i]) >= base + YELLOW
            row["level"] = 0
            if i > 0 and high[i] and high[i - 1]:
                row["level"] = 2
            elif i > 0 and elevated[i] and elevated[i - 1]:
                row["level"] = 1
        out.append(row)
    return out


def episodes(dates: list[date], rows: list[dict]) -> list[dict]:
    """Runs of consecutive red-alert nights."""
    out, start = [], None
    for i, r in enumerate(rows + [{"level": None}]):
        if r["level"] == 2 and start is None:
            start = i
        elif r["level"] != 2 and start is not None:
            run = rows[start:i]
            out.append({"start": dates[start], "end": dates[i - 1], "nights": i - start,
                        "peak_delta": max(x["delta"] for x in run)})
            start = None
    return out


# -------------------------------------------------------------- daily statistics
def robust_z(values: list[float | None], floor: float, window: int = 28,
             min_n: int = 14) -> list[float | None]:
    """(x - median) / (1.4826 * MAD) against the previous `window` days.

    A personal, outlier-resistant version of the standardized residuals used by
    Mishra et al. (28-day sliding baseline). `floor` stops a very quiet baseline
    from turning a 1-unit wobble into a huge score.
    """
    out: list[float | None] = []
    for i, x in enumerate(values):
        hist = [h for h in values[max(0, i - window):i] if h is not None]
        if x is None or len(hist) < min_n:
            out.append(None)
            continue
        med = median(hist)
        scale = max(1.4826 * median(abs(h - med) for h in hist), floor)
        out.append((x - med) / scale)
    return out


def trailing(values: list[float | None], i: int, n: int) -> list[float]:
    """Non-missing values in the n days ending at day i (inclusive)."""
    return [x for x in values[max(0, i - n + 1):i + 1] if x is not None]


def hrv_normal_range(hrv: list[float | None]) -> dict[str, list]:
    """7-day rolling HRV against a personal normal range.

    Following Plews et al., HRV is log-transformed and judged on its 7-day rolling
    mean (needing at least 3 nights in the week) rather than on single nights, and
    its 7-day coefficient of variation is tracked alongside. The normal range is
    the "smallest worthwhile change" idea used by Plews and by Vesterinen et al.:
    baseline mean +/- 0.5 SD.

    Departures: those studies used a short waking measurement; this uses Garmin's
    overnight average. Vesterinen took the SD of the 7-day mean over a fixed 4-week
    block; here the baseline is the nightly values of the 4 weeks before the
    current week, and it rolls forward daily. Values are reported back in ms.
    """
    ln = [math.log(x) if x and x > 0 else None for x in hrv]
    n = len(ln)
    out = {k: [None] * n for k in ("hrv_7", "hrv_cv7", "hrv_low", "hrv_high", "hrv_zone")}
    for i in range(n):
        week = trailing(ln, i, 7)
        if len(week) >= 4 and mean(week) > 0:
            out["hrv_cv7"][i] = 100 * pstdev(week) / mean(week)
        if len(week) < 3:
            continue
        now = mean(week)
        out["hrv_7"][i] = math.exp(now)
        base = [x for x in ln[max(0, i - 34):max(0, i - 6)] if x is not None]
        if len(base) < 14:
            continue
        m, sd = mean(base), pstdev(base)
        out["hrv_low"][i], out["hrv_high"][i] = math.exp(m - 0.5 * sd), math.exp(m + 0.5 * sd)
        out["hrv_zone"][i] = -1 if now < m - 0.5 * sd else (1 if now > m + 0.5 * sd else 0)
    return out


def sleep_regularity(dates: list[date], start: list, end: list) -> dict[str, list]:
    """Sleep Regularity Index, sleep midpoint spread, and social jet lag.

    SRI (Phillips et al.) is the chance of being in the same state, asleep or
    awake, at two moments 24 hours apart, rescaled so 100 is perfectly regular and
    0 is random. Here: minute resolution, noon-to-noon days, over the trailing 7
    nights (at least 5 adjacent pairs).

    Departures: "asleep" means between the start and end of the main sleep Garmin
    recorded, so brief night awakenings and naps are ignored (accelerometer
    studies see those). Social jet lag (Wittmann et al.) is mid-sleep on free days
    minus mid-sleep on work days; free days are taken to be nights ending on a
    Saturday or Sunday, over the trailing 28 days.
    """
    n = len(dates)
    asleep: list[np.ndarray | None] = [None] * n
    mid: list[float | None] = [None] * n
    for i, d in enumerate(dates):
        if start[i] is None or end[i] is None:
            continue
        noon = datetime(d.year, d.month, d.day) - timedelta(hours=12)
        a = int((start[i] - noon).total_seconds() // 60)
        b = int((end[i] - noon).total_seconds() // 60)
        vec = np.zeros(1440, dtype=bool)
        vec[max(0, a):max(0, min(1440, b))] = True
        asleep[i] = vec
        midnight = datetime(d.year, d.month, d.day)
        mid[i] = ((start[i] - midnight).total_seconds() + (end[i] - midnight).total_seconds()) / 7200
    same: list[float | None] = [None] * n       # agreement of night i with night i-1
    for i in range(1, n):
        if asleep[i] is not None and asleep[i - 1] is not None:
            same[i] = float(np.mean(asleep[i] == asleep[i - 1]))
    sri, mid_sd, jetlag = [None] * n, [None] * n, [None] * n
    for i in range(n):
        pairs = [x for x in same[max(0, i - 5):i + 1] if x is not None]
        if len(pairs) >= 5:
            sri[i] = -100 + 200 * mean(pairs)
        week = trailing(mid, i, 7)
        if len(week) >= 5:
            mid_sd[i] = pstdev(week)
        lo = max(0, i - 27)
        free = [mid[j] for j in range(lo, i + 1) if mid[j] is not None and dates[j].weekday() >= 5]
        work = [mid[j] for j in range(lo, i + 1) if mid[j] is not None and dates[j].weekday() < 5]
        if len(free) >= 3 and len(work) >= 8:
            jetlag[i] = mean(free) - mean(work)
    return {"sri_7": sri, "midsleep_h": mid, "midsleep_sd_7": mid_sd, "social_jetlag_28": jetlag}


def rest_activity(dates: list[date], hourly: dict[date, np.ndarray]) -> dict[str, list]:
    """Nonparametric rest-activity rhythm measures (Van Someren et al.) from hourly steps.

    Over the trailing 7 complete days: interdaily stability (IS, 0-1: how alike the
    days are) and intradaily variability (IV, 0-2: how fragmented rest and activity
    are).

    Departures: the originals use wrist-movement counts; this uses step counts,
    which read zero for non-walking movement. Relative amplitude is left out
    because overnight step counts are zero, which pins it at 1.
    """
    n = len(dates)
    out = {"is_7": [None] * n, "iv_7": [None] * n}
    for i in range(6, n):
        days = [hourly.get(dates[j]) for j in range(i - 6, i + 1)]
        if any(d is None for d in days):
            continue
        x = np.concatenate(days).astype(float)
        total_var = float(np.sum((x - x.mean()) ** 2))
        if total_var == 0:
            continue
        profile = np.vstack(days).mean(axis=0)
        out["is_7"][i] = float(len(x) * np.sum((profile - x.mean()) ** 2) / (24 * total_var))
        out["iv_7"][i] = float(len(x) * np.sum(np.diff(x) ** 2) / ((len(x) - 1) * total_var))
    return out


def cosinor(hours: np.ndarray, values: np.ndarray) -> tuple[float, float, float] | None:
    """Single-component 24-hour cosinor fit: (MESOR, amplitude, acrophase hour)."""
    if len(values) < 360 or hours.max() - hours.min() < 20:
        return None
    w = 2 * np.pi * hours / 24
    design = np.column_stack([np.ones_like(w), np.cos(w), np.sin(w)])
    (m, b, g), *_ = np.linalg.lstsq(design, values, rcond=None)
    return float(m), float(math.hypot(b, g)), float((math.atan2(g, b) * 24 / (2 * math.pi)) % 24)


# ------------------------------------------------------------------------ driver
def _events(cfg: Settings) -> list[tuple[date, str]]:
    """Illnesses you logged yourself in <data>/events.csv (columns: date,label)."""
    path = cfg.home / "events.csv"
    if not path.exists():
        return []
    out = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                out.append((date.fromisoformat((row.get("date") or "").strip()),
                            (row.get("label") or "").strip() or "Illness"))
            except ValueError:
                continue
    return sorted(out)


def compute(cfg: Settings, con) -> dict[str, int]:
    span = con.execute("""SELECT min(d), max(d) FROM (SELECT date AS d FROM daily
                          UNION ALL SELECT date FROM sleep)""").fetchone()
    for name, ddl in SCHEMAS.items():
        con.execute(f"CREATE OR REPLACE TABLE {name} ({ddl})")
    if span[0] is None:
        return {}
    dates = [span[0] + timedelta(days=k) for k in range((span[1] - span[0]).days + 1)]
    index = {d: i for i, d in enumerate(dates)}
    n = len(dates)

    def column(sql: str) -> list:
        col = [None] * n
        for d, v in con.execute(sql).fetchall():
            if d in index and v is not None:
                col[index[d]] = v
        return col

    rhr = column("SELECT date, resting_hr FROM daily")
    steps = column("SELECT date, steps FROM daily")
    hrv = column("SELECT d.date, COALESCE(d.hrv_night, s.avg_hrv) FROM daily d LEFT JOIN sleep s USING (date)")
    resp = column("SELECT date, avg_resp FROM sleep")
    s_start = column("SELECT date, start_local FROM sleep")
    s_end = column("SELECT date, end_local FROM sleep")
    # Overnight heart rate as NightSignal defines it: 00:00-07:00, only while not stepping.
    night_hr = column("""
        WITH st AS (SELECT date, ts_local AS t0, value FROM intraday WHERE metric = 'steps')
        SELECT h.date, avg(h.value)
        FROM intraday h LEFT JOIN st
          ON st.date = h.date AND st.t0 = time_bucket(INTERVAL 15 MINUTE, h.ts_local)
        WHERE h.metric = 'hr' AND hour(h.ts_local) < 7 AND CAST(h.ts_local AS DATE) = h.date
          AND COALESCE(st.value, 0) = 0
        GROUP BY h.date HAVING count(*) >= 30""")
    hr_day = column("""SELECT date, avg(value) FROM intraday WHERE metric = 'hr'
                       GROUP BY date HAVING count(*) >= 360""")

    cols: dict[str, list] = {"night_hr": night_hr}

    # Illness: NightSignal on two inputs, plus robust deviations of three signals.
    signal_rows, episode_rows = [], []
    alerts: dict[str, list[dict]] = {}
    for key, series in (("rhr", rhr), ("night", night_hr)):
        rows = nightsignal(series, cfg.nightsignal_window)
        alerts[key] = rows
        for d, r in zip(dates, rows):
            if r["level"] is not None:
                signal_rows.append((d, key, r["value"], r["baseline"], r["delta"], r["level"]))
        for e in episodes(dates, rows):
            episode_rows.append((key, e["start"], e["end"], e["nights"], e["peak_delta"]))
    z_rhr = robust_z(rhr, floor=1.0)
    z_resp = robust_z(resp, floor=0.3)
    z_hrv = robust_z([math.log(x) if x and x > 0 else None for x in hrv], floor=0.05)
    index_col: list[float | None] = []
    for a, b, c in zip(z_rhr, z_resp, z_hrv):
        parts = [x for x in (a, b, -c if c is not None else None) if x is not None]
        index_col.append(mean(parts) if len(parts) >= 2 else None)
    cols.update(z_rhr=z_rhr, z_resp=z_resp, z_hrv=z_hrv, illness_index=index_col)

    cols.update(hrv_normal_range(hrv))
    cols.update(sleep_regularity(dates, s_start, s_end))

    hourly: dict[date, np.ndarray] = {}
    for d, vals in con.execute("""
            SELECT date, list(v ORDER BY h) FROM (
                SELECT CAST(ts_local AS DATE) AS date, hour(ts_local) AS h, sum(value) AS v
                FROM intraday WHERE metric = 'steps' GROUP BY 1, 2)
            GROUP BY date HAVING count(*) = 24""").fetchall():
        hourly[d] = np.array(vals, dtype=float)
    cols.update(rest_activity(dates, hourly))

    mesor, amp, peak = [None] * n, [None] * n, [None] * n
    fetched = con.execute("""
        SELECT date, epoch(ts_local - CAST(date AS TIMESTAMP)) / 3600.0 AS h, value
        FROM intraday WHERE metric = 'hr' ORDER BY date""").fetchnumpy()
    if len(fetched["date"]):
        day_keys = fetched["date"].astype("datetime64[D]")
        cuts = np.flatnonzero(day_keys[1:] != day_keys[:-1]) + 1
        for hours, values, keys in zip(np.split(np.asarray(fetched["h"], dtype=float), cuts),
                                       np.split(np.asarray(fetched["value"], dtype=float), cuts),
                                       np.split(day_keys, cuts)):
            d = keys[0].astype(object)
            fit = cosinor(hours, values)
            if fit and d in index:
                mesor[index[d]], amp[index[d]], peak[index[d]] = fit
    cols.update(hr_mesor=mesor, hr_amp=amp, hr_peak_h=peak)

    # Daily heart rate per step (Chen et al.): mean heart rate / steps, here over
    # the trailing 28 days (the paper works from monthly averages), times 1000.
    dhrps: list[float | None] = []
    for i in range(n):
        both = [(hr_day[j], steps[j]) for j in range(max(0, i - 27), i + 1)
                if hr_day[j] is not None and steps[j]]
        dhrps.append(1000 * mean(h for h, _ in both) / mean(s for _, s in both)
                     if len(both) >= 14 else None)
    cols["dhrps_28"] = dhrps

    # Your own illness log, scored against the alerts.
    event_rows = []
    logged = _events(cfg)
    for d, label in logged:
        for key, rows in alerts.items():
            first = next((dates[i] for i in range(n)
                          if abs((dates[i] - d).days) <= 7 and rows[i]["level"] == 2), None)
            event_rows.append((d, label, key, first, (d - first).days if first else None))
    near = [any(abs((e[1] - d).days) <= 7 or abs((e[2] - d).days) <= 7 or e[1] <= d <= e[2]
                for d, _ in logged) if logged else None for e in episode_rows]

    def load(name: str, arrays: dict) -> None:
        tbl = pa.table(arrays)  # noqa: F841 (read by DuckDB)
        con.execute(f"INSERT INTO {name} SELECT * FROM tbl")

    keep = [i for i in range(n) if any(cols[c][i] is not None for c in RESEARCH_COLS)]
    load("research", {"date": pa.array([dates[i] for i in keep], pa.date32()),
                      **{c: pa.array([cols[c][i] for i in keep], pa.float64()) for c in RESEARCH_COLS}})
    load("signals", {
        "date": pa.array([r[0] for r in signal_rows], pa.date32()),
        "series": pa.array([r[1] for r in signal_rows], pa.string()),
        "value": pa.array([r[2] for r in signal_rows], pa.float64()),
        "baseline": pa.array([r[3] for r in signal_rows], pa.float64()),
        "delta": pa.array([r[4] for r in signal_rows], pa.float64()),
        "level": pa.array([r[5] for r in signal_rows], pa.int32())})
    load("episodes", {
        "series": pa.array([r[0] for r in episode_rows], pa.string()),
        "start_date": pa.array([r[1] for r in episode_rows], pa.date32()),
        "end_date": pa.array([r[2] for r in episode_rows], pa.date32()),
        "nights": pa.array([r[3] for r in episode_rows], pa.int32()),
        "peak_delta": pa.array([r[4] for r in episode_rows], pa.float64()),
        "near_logged_illness": pa.array(near, pa.bool_())})
    load("events", {
        "date": pa.array([r[0] for r in event_rows], pa.date32()),
        "label": pa.array([r[1] for r in event_rows], pa.string()),
        "series": pa.array([r[2] for r in event_rows], pa.string()),
        "first_alert": pa.array([r[3] for r in event_rows], pa.date32()),
        "lead_days": pa.array([r[4] for r in event_rows], pa.int32())})
    return {"research days": len(keep), "alert episodes": len(episode_rows),
            "logged illnesses": len(logged)}


RESEARCH_COLS = [
    "night_hr", "z_rhr", "z_resp", "z_hrv", "illness_index",
    "hrv_7", "hrv_cv7", "hrv_low", "hrv_high", "hrv_zone",
    "sri_7", "midsleep_h", "midsleep_sd_7", "social_jetlag_28",
    "is_7", "iv_7", "hr_mesor", "hr_amp", "hr_peak_h", "dhrps_28",
]

SCHEMAS = {
    "research": "date DATE, " + ", ".join(f"{c} DOUBLE" for c in RESEARCH_COLS),
    "signals": "date DATE, series VARCHAR, value DOUBLE, baseline DOUBLE, delta DOUBLE, level INTEGER",
    "episodes": "series VARCHAR, start_date DATE, end_date DATE, nights INTEGER, "
                "peak_delta DOUBLE, near_logged_illness BOOLEAN",
    "events": "date DATE, label VARCHAR, series VARCHAR, first_alert DATE, lead_days INTEGER",
}
