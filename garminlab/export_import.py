"""Import Garmin's official account export ("Export Your Data" zip).

The export gives years of day-level history in one go: daily summaries, sleep
totals, overnight HRV, VO2 max, training load, readiness and status, and activity
summaries. This module reads that JSON. The minute-level series sit in FIT files
in nested zips, which `fit_import` reads.

Files are matched by name anywhere in the archive, because Garmin has moved
folders around between export versions. `inspect` shows what an archive holds
and which files this importer recognises, so a changed layout is easy to spot.
"""
from __future__ import annotations

import json
import re
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from . import store
from .config import Settings
from .parse_api import Batch, status_name
from .util import LocalClock, find_key, first, integer, num, records, to_date, to_utc

KINDS = [  # (kind, filename pattern) - first match wins
    ("daily", re.compile(r"UDSFile", re.I)),
    ("sleep", re.compile(r"sleepData", re.I)),
    ("health_status", re.compile(r"healthStatusData", re.I)),
    ("vo2max", re.compile(r"MetricsMaxMetData|ActivityVo2Max", re.I)),   # 2023 on | before
    ("training_load", re.compile(r"AcuteTrainingLoad", re.I)),
    ("readiness", re.compile(r"TrainingReadiness", re.I)),
    ("training_status", re.compile(r"TrainingHistory", re.I)),
    ("activities", re.compile(r"summarizedActivities", re.I)),
]


def kind_of(name: str) -> str | None:
    base = PurePosixPath(name).name
    if not base.lower().endswith(".json"):
        return None
    return next((k for k, pat in KINDS if pat.search(base)), None)


def iter_json(source: Path) -> Iterator[tuple[str, Any]]:
    """Yield (name, parsed JSON) for every JSON file in a zip or a folder."""
    if source.is_dir():
        for p in sorted(source.rglob("*.json")):
            try:
                yield str(p.relative_to(source)), json.loads(p.read_text("utf-8-sig"))
            except (ValueError, OSError):
                yield str(p.relative_to(source)), None
        return
    with zipfile.ZipFile(source) as z:
        for info in z.infolist():
            if info.filename.lower().endswith(".json"):
                try:
                    yield info.filename, json.loads(z.read(info).decode("utf-8-sig"))
                except ValueError:
                    yield info.filename, None


# -------------------------------------------------------------------- parsers
def _daily(b: Batch, r: dict) -> bool:
    d = to_date(first(r, "calendarDate", "summaryDate"))
    if d is None:
        return False
    stress = next((a for a in (r.get("allDayStress") or {}).get("aggregatorList") or []
                   if isinstance(a, dict) and str(a.get("type", "")).upper() == "TOTAL"), {})
    bb = r.get("bodyBattery") or {}
    stat = {str(s.get("bodyBatteryStatType", "")).upper(): integer(first(s, "statsValue", "value"))
            for s in bb.get("bodyBatteryStatList") or [] if isinstance(s, dict)}
    floors_m = num(first(r, "floorsAscendedInMeters"))
    avg_stress = integer(first(stress, "averageStressLevel") or first(r, "averageStressLevel"))
    max_stress = integer(first(stress, "maxStressLevel") or first(r, "maxStressLevel"))
    b.day(
        d,
        steps=integer(first(r, "totalSteps")),
        distance_m=num(first(r, "totalDistanceMeters")),
        floors=round(floors_m / 3.048, 1) if floors_m is not None else num(first(r, "floorsAscended")),
        total_kcal=num(first(r, "totalKilocalories")),
        active_kcal=num(first(r, "activeKilocalories")),
        resting_hr=integer(first(r, "restingHeartRate", "currentDayRestingHeartRate")),
        min_hr=integer(first(r, "minHeartRate")),
        max_hr=integer(first(r, "maxHeartRate")),
        avg_stress=avg_stress if avg_stress is not None and avg_stress >= 0 else None,
        max_stress=max_stress if max_stress is not None and max_stress >= 0 else None,
        bb_high=stat.get("HIGHEST") or integer(first(r, "bodyBatteryHighestValue")),
        bb_low=stat.get("LOWEST") or integer(first(r, "bodyBatteryLowestValue")),
        bb_charged=integer(first(bb, "chargedValue") or first(r, "bodyBatteryChargedValue")),
        bb_drained=integer(first(bb, "drainedValue") or first(r, "bodyBatteryDrainedValue")),
        moderate_min=integer(first(r, "moderateIntensityMinutes")),
        vigorous_min=integer(first(r, "vigorousIntensityMinutes")),
        sedentary_s=integer(first(r, "sedentarySeconds")),
        active_s=integer(first(r, "activeSeconds")),
    )
    return True


def _sleep(b: Batch, r: dict) -> bool:
    start = to_utc(first(r, "sleepStartTimestampGMT", "sleepStartTimestampGmt"))
    end = to_utc(first(r, "sleepEndTimestampGMT", "sleepEndTimestampGmt"))
    d = to_date(first(r, "calendarDate"))
    if start is None or end is None or d is None:
        return False
    clock = LocalClock(b.tz)
    scores = r.get("sleepScores") or {}
    stages = {k: integer(first(r, f"{k}SleepSeconds")) for k in ("deep", "light", "rem", "awake")}
    asleep = [stages[k] for k in ("deep", "light", "rem") if stages[k] is not None]
    b.sleep[d] = {
        "date": d, "start_utc": start, "end_utc": end,
        "start_local": clock(start), "end_local": clock(end),
        "total_s": integer(first(r, "sleepTimeSeconds")) or (sum(asleep) if asleep else None),
        "deep_s": stages["deep"], "light_s": stages["light"],
        "rem_s": stages["rem"], "awake_s": stages["awake"],
        "score": integer(first(scores, "overallScore")
                         or first(scores.get("overall") or {}, "value")),
        "avg_resp": num(first(r, "averageRespiration", "averageRespirationValue")),
        "low_resp": num(first(r, "lowestRespiration", "lowestRespirationValue")),
        "avg_spo2": num(find_key(r.get("spo2SleepSummary"), "averageSPO2")),
        "avg_sleep_stress": num(first(r, "avgSleepStress")),
        "avg_hrv": None,
    }
    return True


def _health_status(b: Batch, r: dict) -> bool:
    """Overnight HRV from the Health Status file. Only the value is kept: this
    file's limits and status (IN_RANGE, ABOVE ...) belong to the Health Status
    feature and are not the balanced range and status (BALANCED, LOW ...) that
    the HRV files and the API give, which is what those columns hold."""
    d = to_date(first(r, "calendarDate"))
    hit = False
    for m in r.get("metrics") or []:
        if d and isinstance(m, dict) and str(m.get("type", "")).upper() == "HRV":
            value = _positive(first(m, "value"))
            b.day(d, hrv_night=value)
            hit = hit or value is not None
    return hit


def _positive(v: Any) -> float | None:
    f = num(v)
    return f if f is not None and f > 0 else None


def _stamp(r: dict):
    """When a record was written. These files hold several records per day, in
    no fixed order, with times as ISO strings or epoch milliseconds."""
    return to_utc(first(r, "timestamp", "updateTimestamp", "timestampGmt"))


def _vo2max(b: Batch, r: dict) -> bool:
    d = to_date(first(r, "calendarDate"))
    v = num(first(r, "vo2MaxPreciseValue", "vo2MaxValue"))
    if d is None or v is None or not 10 < v < 100:
        return False
    if "cycl" in str(first(r, "sport", "subSport") or "").lower() and "vo2max" in b.daily.get(d, {}):
        return True            # keep the running/generic value when both exist
    b.day_at(d, _stamp(r), vo2max=v)
    return True


def _training_load(b: Batch, r: dict) -> bool:
    d = to_date(first(r, "calendarDate"))
    acute = num(first(r, "dailyTrainingLoadAcute"))
    if d is None or acute is None:
        return False
    b.day_at(d, _stamp(r), load_acute=acute, load_chronic=num(first(r, "dailyTrainingLoadChronic")))
    return True


def _readiness(b: Batch, r: dict) -> bool:
    d = to_date(first(r, "calendarDate"))
    score = integer(first(r, "score"))
    weekly = _positive(first(r, "hrvWeeklyAverage"))     # Garmin's 7-day HRV, from Aug 2023
    if d is None or (score is None and weekly is None):
        return False
    b.day_at(d, _stamp(r), readiness=score, hrv_weekly=weekly)   # latest of the day, as the API parser
    return True


def _training_status(b: Batch, r: dict) -> bool:
    d = to_date(first(r, "calendarDate"))
    status = status_name(first(r, "trainingStatus", "trainingStatus2FeedbackPhrase"))
    if d is None or status is None:
        return False
    b.day_at(d, _stamp(r), training_status=status)
    return True


def _activity(b: Batch, r: dict) -> bool:
    if r.get("activityId") is None:
        return False
    start = to_utc(first(r, "startTimeLocal"))          # epoch ms, local wall-clock
    dur_ms, dist_cm, gain_cm = (num(first(r, k)) for k in ("duration", "distance", "elevationGain"))
    moving_ms = _positive(first(r, "movingDuration"))
    atype = r.get("activityType")
    b.activities[int(r["activityId"])] = {
        "activity_id": int(r["activityId"]),
        "start_local": start, "date": start.date() if start else None,
        "type": atype.get("typeKey") if isinstance(atype, dict) else (atype if isinstance(atype, str) else None),
        "name": first(r, "name", "activityName") if isinstance(first(r, "name", "activityName"), str) else None,
        "duration_s": dur_ms / 1000 if dur_ms is not None else None,    # export: milliseconds
        "moving_s": moving_ms / 1000 if moving_ms is not None else None,
        "distance_m": dist_cm / 100 if dist_cm is not None else None,   # export: centimetres
        "elev_gain_m": gain_cm / 100 if gain_cm is not None else None,  # export: centimetres
        "avg_hr": num(first(r, "avgHr", "averageHR")), "max_hr": num(first(r, "maxHr", "maxHR")),
        "kcal": None,                                   # export calorie units are inconsistent
        "training_load": num(first(r, "activityTrainingLoad")),
    }
    return True


PARSERS = {"daily": _daily, "sleep": _sleep, "health_status": _health_status,
           "vo2max": _vo2max, "training_load": _training_load,
           "readiness": _readiness, "training_status": _training_status,
           "activities": _activity}


# --------------------------------------------------------------------- driver
def run(cfg: Settings, source: Path) -> dict[str, dict[str, int]]:
    batch = Batch(cfg.tz)
    report: dict[str, dict[str, int]] = {}
    for name, doc in iter_json(source):
        kind = kind_of(name)
        if kind is None or doc is None:
            continue
        recs = records(doc)
        ok = sum(1 for r in recs if PARSERS[kind](batch, r))
        slot = report.setdefault(kind, {"files": 0, "records": 0, "parsed": 0})
        slot["files"] += 1
        slot["records"] += len(recs)
        slot["parsed"] += ok
    con = store.connect(cfg.warehouse)
    store.upsert_daily(con, batch.daily)
    store.upsert_sleep(con, batch.sleep)
    store.upsert_activities(con, batch.activities)
    con.close()
    return report


def inspect(source: Path) -> list[dict]:
    """Group the archive's JSON files by name pattern; show keys and date span."""
    groups: dict[str, dict] = {}
    for name, doc in iter_json(source):
        base = PurePosixPath(name).name
        pattern = re.sub(r"\d{4}-\d{2}-\d{2}", "<date>", base)
        pattern = re.sub(r"\d{5,}", "<id>", pattern)
        folder = str(PurePosixPath(name).parent)
        g = groups.setdefault(f"{folder}/{pattern}", {
            "pattern": f"{folder}/{pattern}", "kind": kind_of(name) or "-", "files": 0,
            "records": 0, "keys": set(), "first": None, "last": None})
        g["files"] += 1
        recs = records(doc) if doc is not None else []
        g["records"] += len(recs)
        for i, r in enumerate(recs):
            if i < 200:
                g["keys"].update(r.keys())
            d: date | None = to_date(first(r, "calendarDate"))
            if d:
                g["first"] = d if g["first"] is None or d < g["first"] else g["first"]
                g["last"] = d if g["last"] is None or d > g["last"] else g["last"]
    out = sorted(groups.values(), key=lambda g: (g["kind"] == "-", g["pattern"]))
    for g in out:
        g["keys"] = sorted(g["keys"])
    return out
