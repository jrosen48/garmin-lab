"""Turn raw Garmin Connect API responses into warehouse rows.

Each parser is tolerant: missing or renamed fields produce nulls, never errors.
Raw responses are kept on disk, so a parser can be fixed and re-run at any time
with `python -m garminlab transform --all`.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from .util import LocalClock, find_key, first, integer, num, to_date, to_utc

STAGES = {0: "deep", 1: "light", 2: "rem", 3: "awake"}


class Batch:
    """Accumulates rows from many responses before one write to the warehouse."""

    def __init__(self, tz: ZoneInfo):
        self.tz = tz
        self.daily: dict[date, dict] = {}
        self.sleep: dict[date, dict] = {}
        self.points: dict[tuple, tuple] = {}
        self.stages: list[tuple] = []
        self.activities: dict[int, dict] = {}
        self._stamp: dict[tuple, Any] = {}      # (date, column) -> time of the value held

    def day(self, d: date, **values: Any) -> None:
        row = self.daily.setdefault(d, {"date": d})
        row.update({k: v for k, v in values.items() if v is not None})

    def day_at(self, d: date, ts, **values: Any) -> None:
        """Like day(), for sources that hold several records per day: the record
        with the latest timestamp wins, whatever order the records arrive in."""
        row = self.daily.setdefault(d, {"date": d})
        for k, v in values.items():
            if v is None:
                continue
            seen = self._stamp.get((d, k))
            if ts is None:
                if k in row:                   # undated record never replaces a value
                    continue
            elif seen is not None and ts < seen:
                continue
            row[k] = v
            if ts is not None:
                self._stamp[(d, k)] = ts

    def point(self, d: date, metric: str, ts_utc, clock: LocalClock, value) -> None:
        v = num(value)
        if ts_utc is None or v is None:
            return
        self.points[(d, metric, ts_utc)] = (clock(ts_utc), v)


def _clock(b: Batch, doc: dict) -> LocalClock:
    return LocalClock(b.tz, to_utc(first(doc, "startTimestampGMT")),
                      to_utc(first(doc, "startTimestampLocal")))


def _column(doc: dict, descriptor_key: str, wanted: str, default: int) -> int:
    """Index of a named column in Garmin's [ts, ...] arrays, via its descriptor list."""
    for d in doc.get(descriptor_key) or []:
        if isinstance(d, dict) and wanted in d.values():
            idx = next((v for k, v in d.items()
                        if k.lower().endswith("index") and isinstance(v, int)), None)
            if idx is not None:
                return idx
    return default


def summary(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    b.day(
        d,
        steps=integer(first(doc, "totalSteps")),
        distance_m=num(first(doc, "totalDistanceMeters")),
        floors=num(first(doc, "floorsAscended")),
        total_kcal=num(first(doc, "totalKilocalories")),
        active_kcal=num(first(doc, "activeKilocalories")),
        resting_hr=integer(first(doc, "restingHeartRate")),
        min_hr=integer(first(doc, "minHeartRate")),
        max_hr=integer(first(doc, "maxHeartRate")),
        avg_stress=_stress(first(doc, "averageStressLevel")),
        max_stress=_stress(first(doc, "maxStressLevel")),
        bb_high=integer(first(doc, "bodyBatteryHighestValue")),
        bb_low=integer(first(doc, "bodyBatteryLowestValue")),
        bb_charged=integer(first(doc, "bodyBatteryChargedValue")),
        bb_drained=integer(first(doc, "bodyBatteryDrainedValue")),
        moderate_min=integer(first(doc, "moderateIntensityMinutes")),
        vigorous_min=integer(first(doc, "vigorousIntensityMinutes")),
        sedentary_s=integer(first(doc, "sedentarySeconds")),
        active_s=integer(first(doc, "activeSeconds")),
    )


def _stress(v: Any) -> int | None:
    i = integer(v)
    return i if i is not None and i >= 0 else None   # -1/-2 mean "not measured"


def heart_rate(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    clock = _clock(b, doc)
    b.day(d, resting_hr=integer(first(doc, "restingHeartRate")),
          min_hr=integer(first(doc, "minHeartRate")),
          max_hr=integer(first(doc, "maxHeartRate")))
    for row in doc.get("heartRateValues") or []:
        if isinstance(row, list) and len(row) >= 2 and row[1]:
            b.point(d, "hr", to_utc(row[0]), clock, row[1])


def stress(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    clock = _clock(b, doc)
    b.day(d, avg_stress=_stress(first(doc, "avgStressLevel")),
          max_stress=_stress(first(doc, "maxStressLevel")))
    for row in doc.get("stressValuesArray") or []:
        if isinstance(row, list) and len(row) >= 2 and (num(row[1]) or -1) >= 0:
            b.point(d, "stress", to_utc(row[0]), clock, row[1])
    col = _column(doc, "bodyBatteryValueDescriptorsDTOList", "bodyBatteryLevel", 2)
    for row in doc.get("bodyBatteryValuesArray") or []:
        if isinstance(row, list) and len(row) > col:
            b.point(d, "body_battery", to_utc(row[0]), clock, row[col])
        elif isinstance(row, list) and len(row) == 2:
            b.point(d, "body_battery", to_utc(row[0]), clock, row[1])


def steps(b: Batch, d: date, doc: Any) -> None:
    clock = LocalClock(b.tz)
    for row in doc if isinstance(doc, list) else []:
        if isinstance(row, dict):
            b.point(d, "steps", to_utc(first(row, "startGMT")), clock, first(row, "steps"))


def respiration(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    clock = _clock(b, doc)
    for row in doc.get("respirationValuesArray") or []:
        if isinstance(row, list) and len(row) >= 2 and (num(row[1]) or 0) > 0:
            b.point(d, "respiration", to_utc(row[0]), clock, row[1])


def sleep(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    dto = doc.get("dailySleepDTO") or {}
    start = to_utc(first(dto, "sleepStartTimestampGMT"))
    end = to_utc(first(dto, "sleepEndTimestampGMT"))
    if start is None or end is None:
        return
    clock = LocalClock(b.tz, start, to_utc(first(dto, "sleepStartTimestampLocal")))
    scores = dto.get("sleepScores") or {}
    b.sleep[d] = {
        "date": d, "start_utc": start, "end_utc": end,
        "start_local": clock(start), "end_local": clock(end),
        "total_s": integer(first(dto, "sleepTimeSeconds")),
        "deep_s": integer(first(dto, "deepSleepSeconds")),
        "light_s": integer(first(dto, "lightSleepSeconds")),
        "rem_s": integer(first(dto, "remSleepSeconds")),
        "awake_s": integer(first(dto, "awakeSleepSeconds")),
        "score": integer(first(scores.get("overall") or {}, "value")
                         or first(scores, "overallScore")),
        "avg_resp": num(first(dto, "averageRespirationValue")),
        "low_resp": num(first(dto, "lowestRespirationValue")),
        "avg_spo2": num(first(dto, "averageSpO2Value", "avgSpO2")),
        "avg_sleep_stress": num(first(dto, "avgSleepStress")),
        "avg_hrv": num(first(doc, "avgOvernightHrv") or first(dto, "avgSleepHRV")),
    }
    b.day(d, hrv_night=num(first(doc, "avgOvernightHrv")),
          hrv_status=first(doc, "hrvStatus"))
    for lvl in doc.get("sleepLevels") or []:
        s, e = to_utc(first(lvl, "startGMT")), to_utc(first(lvl, "endGMT"))
        stage = STAGES.get(integer(first(lvl, "activityLevel")))
        if s and e and stage:
            b.stages.append((d, s, e, clock(s), clock(e), stage))
    for row in doc.get("hrvData") or []:
        if isinstance(row, dict):
            b.point(d, "hrv", to_utc(first(row, "startGMT")), clock, first(row, "value"))


def hrv(b: Batch, d: date, doc: Any) -> None:
    if not isinstance(doc, dict):
        return
    s = doc.get("hrvSummary") or {}
    base = s.get("baseline") or {}
    b.day(d, hrv_night=num(first(s, "lastNightAvg")), hrv_weekly=num(first(s, "weeklyAvg")),
          hrv_base_low=num(first(base, "balancedLow")),
          hrv_base_high=num(first(base, "balancedUpper")),
          hrv_status=first(s, "status"))
    clock = _clock(b, doc)
    for row in doc.get("hrvReadings") or []:
        if isinstance(row, dict):
            b.point(d, "hrv", to_utc(first(row, "readingTimeGMT")), clock,
                    first(row, "hrvValue"))


def max_metrics(b: Batch, d: date, doc: Any) -> None:
    v = num(find_key(doc, "vo2MaxPreciseValue")) or num(find_key(doc, "vo2MaxValue"))
    if v and 10 < v < 100:
        b.day(d, vo2max=v)


def training_readiness(b: Batch, d: date, doc: Any) -> None:
    snaps = [s for s in (doc if isinstance(doc, list) else [doc]) if isinstance(s, dict)]
    snaps = [s for s in snaps if integer(s.get("score")) is not None]
    if snaps:
        latest = max(snaps, key=lambda s: str(first(s, "timestamp") or ""))
        b.day(d, readiness=integer(latest.get("score")))


def training_status(b: Batch, d: date, doc: Any) -> None:
    b.day(d, load_acute=num(find_key(doc, "dailyTrainingLoadAcute")),
          load_chronic=num(find_key(doc, "dailyTrainingLoadChronic")),
          training_status=status_name(find_key(doc, "trainingStatusFeedbackPhrase")))


def _text(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def status_name(v: Any) -> str | None:
    """Training status as one word: 'PRODUCTIVE_1' -> 'PRODUCTIVE'; no status -> None.

    The API gives a feedback phrase with a numeric suffix, the export a plain
    status; both are stored the same way so the column has one vocabulary.
    """
    if not isinstance(v, str) or not v.strip():
        return None
    name = re.sub(r"_\d+$", "", v.strip().upper())
    return None if name in ("NO_STATUS", "NO_RESULT") else name


def activities(b: Batch, _d: date | None, doc: Any) -> None:
    for a in doc if isinstance(doc, list) else []:
        if not isinstance(a, dict) or a.get("activityId") is None:
            continue
        start = to_utc(first(a, "startTimeLocal"))   # already local wall-clock
        atype = a.get("activityType")
        b.activities[int(a["activityId"])] = {
            "activity_id": int(a["activityId"]),
            "start_local": start, "date": start.date() if start else None,
            "type": atype.get("typeKey") if isinstance(atype, dict) else _text(atype),
            "name": _text(first(a, "activityName")),
            "duration_s": num(first(a, "duration")),
            "moving_s": num(first(a, "movingDuration")),
            "distance_m": num(first(a, "distance")),
            "elev_gain_m": num(first(a, "elevationGain")),
            "avg_hr": num(first(a, "averageHR")), "max_hr": num(first(a, "maxHR")),
            "kcal": num(first(a, "calories")),
            "training_load": num(first(a, "activityTrainingLoad")),
        }


# endpoint name -> (Garmin client method, parser). `sync` fetches these per day.
INTRADAY = {
    "heart_rate": ("get_heart_rates", heart_rate),
    "stress": ("get_stress_data", stress),
    "steps": ("get_steps_data", steps),
    "sleep": ("get_sleep_data", sleep),
    "hrv": ("get_hrv_data", hrv),
    "respiration": ("get_respiration_data", respiration),
}
DAILY = {
    "summary": ("get_user_summary", summary),
    "max_metrics": ("get_max_metrics", max_metrics),
    "training_readiness": ("get_training_readiness", training_readiness),
    "training_status": ("get_training_status", training_status),
}
ENDPOINTS = {**INTRADAY, **DAILY}


def parse(b: Batch, endpoint: str, d: date | None, doc: Any) -> None:
    if doc is None:
        return
    if endpoint == "activities":
        activities(b, d, doc)
    elif endpoint in ENDPOINTS:
        ENDPOINTS[endpoint][1](b, d, doc)


__all__ = ["Batch", "ENDPOINTS", "INTRADAY", "DAILY", "parse", "to_date"]
