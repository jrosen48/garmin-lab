"""Running fitness from workout traces: the rules on hand-worked cases, then a small
warehouse of made-up runs through publish. Run: python -m pytest tests -q"""
import math
import time
from datetime import date, datetime, timedelta

import duckdb
import numpy as np
import pytest

from garminlab import fit_decode as fd
from garminlab import fitness, publish, store, workouts
from garminlab.config import Settings


def test_hill_cost_is_minettis_running_polynomial():
    assert fitness.hill_cost([0.0])[0] == 0.0
    # their fit at +10%: 5.97 J/kg/m against 3.6 on the level (they measured 5.77)
    assert fitness.hill_cost([0.10])[0] == pytest.approx(math.log(5.968214 / 3.6), abs=1e-6)
    assert fitness.hill_cost([-0.05])[0] < 0 < fitness.hill_cost([0.05])[0]
    assert fitness.hill_cost([float("nan")])[0] == 0.0          # no altitude: treated as level
    assert fitness.hill_cost([0.9])[0] == fitness.hill_cost([0.3])[0]


def test_drift_compares_speed_per_heartbeat_between_halves():
    minute = np.arange(5, 45)
    speed = np.full(40, 2.8)
    hr = np.r_[np.full(20, 140.0), np.full(20, 147.0)]
    assert fitness.drift_pct(minute, speed, hr) == pytest.approx((1 - 140 / 147) * 100)
    # slowing down with a flat heart rate is the same thing
    assert fitness.drift_pct(minute, np.r_[np.full(20, 3.0), np.full(20, 2.7)], np.full(40, 140.0)) == pytest.approx(10.0)
    assert fitness.drift_pct(minute[:29], speed[:29], hr[:29]) is None          # too short
    broken = np.r_[np.arange(5, 25), np.arange(40, 60)]                         # a 15-minute stop
    assert fitness.drift_pct(broken, speed, hr) is None


def test_hill_share_is_the_part_of_the_textbook_cost_that_shows():
    hills = np.linspace(-0.2, 0.2, 40)
    assert fitness.hill_share(-0.03 - 0.5 * hills, hills) == pytest.approx(0.5)   # -0.03: drift, not hills
    assert fitness.hill_share(-1.7 * hills, hills) == 1.0                         # never more than all of it
    assert fitness.hill_share(0.4 * hills, hills) == 0.0                          # nor less than none
    assert fitness.hill_share(-0.5 * hills[:20], hills[:20]) is None              # too few runs
    assert fitness.hill_share(np.zeros(40), np.zeros(40)) is None                 # no hills to learn from


def test_pace_slope_compares_runs_within_a_quarter_only():
    dates, speeds, hrs = [], [], []
    for quarter, level in enumerate((150, 140, 130, 120)):       # fitter every quarter
        for k in range(10):
            dates.append(date(2025, 1 + 3 * quarter, 1 + k))
            speeds.append(2.5 + 0.05 * k + 0.2 * quarter)        # and faster
            hrs.append(level + 20 * (speeds[-1] - 2.5))
    assert fitness.pace_slope(dates, speeds, hrs) == pytest.approx(20.0)
    assert fitness.pace_slope(dates[:20], speeds[:20], hrs[:20]) is None           # too few runs
    assert fitness.pace_slope(dates, speeds, [200 - h for h in hrs]) is None       # falls with speed


def test_only_minutes_of_real_running_are_kept():
    def bins(**changes):
        base = {"workout_id": np.array([1, 1, 1]), "minute": np.array([5.0, 6.0, 7.0]),
                "n": np.full(3, 60.0), "span": np.full(3, 59.0), "hr": np.full(3, 140.0),
                "cadence": np.full(3, 168.0), "dist_first": np.array([0.0, 170.0, 340.0]),
                "dist_last": np.array([165.0, 335.0, 505.0]),
                "alt_first": np.array([100.0, 100.0, 100.0]), "alt_last": np.array([100.0, 100.0, 100.0])}
        return {**base, **{k: np.asarray(v, dtype=float) for k, v in changes.items()}}

    keep, speed, cost = fitness.running_minutes(bins())
    assert keep.tolist() == [True, True, True] and speed[0] == pytest.approx(165 / 59) and not cost.any()
    assert fitness.running_minutes(bins(minute=[3, 4, 5]))[0].tolist() == [False, False, True]     # warming up
    assert fitness.running_minutes(bins(cadence=[168, 110, 168]))[0].tolist() == [True, False, True]   # walking
    assert fitness.running_minutes(bins(span=[59, 20, 59]))[0].tolist() == [True, False, True]     # paused
    assert fitness.running_minutes(bins(hr=[140, float("nan"), 140]))[0].tolist() == [True, False, True]
    # a steady 5% climb: 5 m up per 100 m, taken over the neighbouring minutes
    climb = fitness.running_minutes(bins(alt_first=[100, 108.5, 117], alt_last=[108.25, 116.75, 125.25]))[2]
    assert climb[1] == pytest.approx(fitness.hill_cost([25.25 / 505])[0])


def _run(start: int, speed: float, sport: str = "running", minutes: int = 45, hr=None):
    """A recording with a reading every 10 s: steady speed, heart rate 5% higher in
    the second half of the minutes that count, averaging 110 + 20 x speed overall."""
    t = np.arange(0, minutes * 60, 10)
    base = (110 + 20 * speed) / 1.025
    beats = np.where(t < (5 + (minutes - 5) // 2) * 60, base, base * 1.05) if hr is None else np.full(len(t), hr)
    nan = np.full(len(t), np.nan)
    points = {"t": t.astype(np.int64), "lat": nan, "lon": nan, "dist_m": speed * t, "speed": np.full(len(t), speed),
              "alt_m": nan, "hr": beats, "cadence": np.full(len(t), 170.0), "power": nan, "temp_c": nan}
    assert set(points) == {"t", *fd.POINT_COLS}
    return {"name": "r", "kind": "workout", "device": 1, "device_name": "watch", "offset": -18000, "start": start,
            "summary": {"sport": sport, "timer_s": minutes * 60.0, "points": len(t)}, "laps": [], "points": points}


def test_made_up_runs_through_the_warehouse_and_publish(tmp_path):
    cfg = Settings(home=tmp_path, app_data=tmp_path / "app")
    con = store.connect(cfg.warehouse)
    loader = workouts.Loader(con, cfg.timezone, 0, int(time.time()) + 10 ** 9)
    first = datetime(2025, 1, 5, 13, 0)
    speeds = [2.6, 2.7, 2.8, 2.9, 3.0]
    for k in range(36):                                          # nine runs in each quarter of 2025
        start = int((first + timedelta(days=10 * k) - datetime(1970, 1, 1)).total_seconds())
        loader.add(_run(start, speeds[k % 5]))
    extra = int((datetime(2025, 12, 30, 13, 0) - datetime(1970, 1, 1)).total_seconds())
    loader.add(_run(extra, 2.8, sport="cycling"))                # not a run
    loader.add(_run(extra + 86400, 2.8, minutes=12))             # seven minutes after the warm-up: too short
    loader.add(_run(extra + 2 * 86400, 2.8, hr=80.0))            # the watch lost the pulse
    loader.add(_run(extra + 3 * 86400, 2.0, minutes=20))         # a real run, but 29% off the usual pace
    loader.finish()

    info = fitness.compute(con)
    # heart rate is stored in whole beats, hence the tolerances below
    assert info["ref_pace_s"] == 355                                          # 1000 / 2.8 = 357 s/km
    assert info["slope_bpm_per_ms"] == pytest.approx(20.0, abs=0.5)
    assert (info["runs"], info["runs_with_hr_at_pace"], info["runs_with_drift"]) == (37, 36, 36)
    rows = con.execute("SELECT run_min, run_speed, run_hr, hr_at_pace, drift_pct FROM workout_fitness "
                       "WHERE hr_at_pace IS NOT NULL").fetchall()
    for run_min, run_speed, run_hr, hr_at_pace, drift in rows:
        assert run_min == 40 and run_hr == pytest.approx(110 + 20 * run_speed, abs=0.6)
        assert hr_at_pace == pytest.approx(110 + 20 * 1000 / 355, abs=0.8)    # the same fitness every time
        assert drift == pytest.approx((1 - 1 / 1.05) * 100, abs=0.4)
    assert con.execute("SELECT run_min, hr_at_pace, drift_pct FROM workout_fitness WHERE hr_at_pace IS NULL"
                       ).fetchall() == [(15, None, None)]
    con.close()

    meta = publish.run(cfg)
    assert meta["fitness"]["ref_pace_s"] == 355
    app = duckdb.connect()
    days, drifts, level = app.execute(
        f"SELECT count(run_hr_at_pace), count(run_drift_pct), avg(run_hr_at_pace) "
        f"FROM '{cfg.app_data}/daily.parquet'").fetchone()
    assert (days, drifts) == (36, 36) and level == pytest.approx(166.3, abs=0.5)
    assert app.execute(f"SELECT count(hr_at_pace), count(run_min) FROM '{cfg.app_data}/workouts.parquet'"
                       ).fetchone() == (36, 37)


def test_no_workouts_publishes_empty_fitness(tmp_path):
    cfg = Settings(home=tmp_path, app_data=tmp_path / "app")
    assert publish.run(cfg)["fitness"] == {}
