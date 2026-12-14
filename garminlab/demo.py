"""Synthetic data in Garmin's own shapes, so the whole pipeline and the app can
run before any real data exists. Everything here is SIMULATED; the app shows a
"Demo data" badge whenever it is reading these files.

Two sources are faked, mirroring the real ones:
  demo/raw/...        per-day Garmin Connect API responses (minute-level)
  demo/export.zip     an account export (years of day-level history)
"""
from __future__ import annotations

import json
import math
import random
import shutil
import zipfile
from datetime import date, datetime, timedelta, timezone

from . import config, export_import, publish, sync

UTC = timezone.utc


def _g(dt: datetime) -> str:              # Garmin's zoneless GMT string
    return dt.strftime("%Y-%m-%dT%H:%M:%S.0")


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=UTC).timestamp() * 1000)


class Person:
    """Slow-moving state shared by both fake sources so they agree."""

    def __init__(self, seed: int = 7, illnesses: tuple[date, ...] = ()):
        self.rng = random.Random(seed)
        self.cache: dict[date, dict] = {}
        self.illnesses = illnesses        # symptom-onset dates of simulated infections

    def sick(self, d: date) -> float:
        """0..1 severity: builds over the 2 days before onset, fades over the 5 after."""
        level = 0.0
        for onset in self.illnesses:
            k = (d - onset).days
            if -2 <= k <= 5:
                level = max(level, {-2: 0.5, -1: 0.8, 0: 1.0, 1: 1.0, 2: 0.8, 3: 0.6, 4: 0.35, 5: 0.15}[k])
        return level

    def day(self, d: date) -> dict:
        if d in self.cache:
            return self.cache[d]
        r = random.Random(d.toordinal())
        t = d.toordinal()
        season = math.cos((d.timetuple().tm_yday - 15) / 365 * 2 * math.pi)   # +1 mid-January
        fitness = math.sin(t / 240) * 0.6 + (t % 1500) / 1500 * 0.4
        ill = self.sick(d)
        workout = r.random() < (0.5 if d.weekday() < 5 else 0.7) and ill < 0.5
        rhr = 54 + 2.0 * season - 2.5 * fitness + r.gauss(0, 1.2) + 8 * ill
        late = max(0.0, r.gauss(0.2 if d.weekday() in (5, 6) else 0, 0.5))
        bed = -1.2 + late + r.gauss(0, 0.35)                # hours from local midnight
        wake = 6.4 + 0.6 * late + (0.7 if d.weekday() in (5, 6) else 0) + r.gauss(0, 0.3)
        out = {
            "rhr": rhr, "bed": bed, "wake": wake, "workout": workout,
            "workout_start": r.choice([6.8, 12.2, 17.5]) + r.random() * 0.5,
            "workout_min": r.choice([30, 40, 45, 60, 90]),
            "hrv": (46 + 5 * fitness - 2.5 * season - 6 * late + r.gauss(0, 3)) * (1 - 0.3 * ill),
            "resp": 13.6 + r.gauss(0, 0.25) + 2.0 * ill,
            "vo2": 47.5 + 2.5 * fitness + r.gauss(0, 0.15),
            "kind": r.choice(["running", "running", "cycling", "hiking", "walking"]),
        }
        self.cache[d] = out
        return out


def _api_day(p: Person, d: date, tz) -> dict[str, object]:
    """All endpoint responses for one local calendar day."""
    s, r = p.day(d), random.Random(d.toordinal() * 31)
    midnight_local = datetime(d.year, d.month, d.day, tzinfo=tz)
    day0 = midnight_local.astimezone(UTC).replace(tzinfo=None)
    nxt = p.day(d + timedelta(days=1))
    sleep_start = day0 + timedelta(hours=s["bed"])
    sleep_end = day0 + timedelta(hours=s["wake"])
    next_bed = day0 + timedelta(hours=24 + nxt["bed"])
    w0 = day0 + timedelta(hours=s["workout_start"])
    w1 = w0 + timedelta(minutes=s["workout_min"])
    off = midnight_local.utcoffset()

    def asleep(t):
        return t < sleep_end or t >= next_bed

    def working(t):
        return s["workout"] and w0 <= t < w1

    stamps = {"startTimestampGMT": _g(day0), "startTimestampLocal": _g(day0 + off),
              "endTimestampGMT": _g(day0 + timedelta(days=1)), "calendarDate": d.isoformat()}

    hr_vals, walk = [], 0.0
    for i in range(720):
        t = day0 + timedelta(minutes=2 * i)
        walk = 0.92 * walk + r.gauss(0, 2.2)
        if asleep(t):
            v = s["rhr"] + 1 + 3 * math.sin(i / 22) + walk * 0.4
        elif working(t):
            v = 138 + 14 * math.sin((t - w0).seconds / 500) + walk
        else:
            v = s["rhr"] + 17 + 6 * math.sin((i - 180) / 115) + walk * 1.6
        hr_vals.append([_ms(t), None if r.random() < 0.01 else int(round(v))])
    heart = {**stamps, "restingHeartRate": int(round(s["rhr"])),
             "minHeartRate": min(v for _, v in hr_vals if v), "maxHeartRate": max(v for _, v in hr_vals if v),
             "heartRateValueDescriptors": [{"key": "timestamp", "index": 0}, {"key": "heartrate", "index": 1}],
             "heartRateValues": hr_vals}

    stress_vals, bb_vals, steps_rows, resp_vals = [], [], [], []
    bb, walk = 28 + r.random() * 12, 0.0
    for i in range(480):
        t = day0 + timedelta(minutes=3 * i)
        walk = 0.9 * walk + r.gauss(0, 5)
        if working(t):
            lvl, bb = -2, bb - 0.55
        elif asleep(t):
            lvl, bb = int(max(3, 16 + walk)), bb + (0.52 if t < sleep_end else 0.2)
        else:
            lvl = int(min(96, max(8, 36 + 14 * math.sin(i / 60) + walk * 1.8)))
            bb -= 0.085 + lvl / 900
        bb = min(100.0, max(5.0, bb))
        stress_vals.append([_ms(t), lvl])
        bb_vals.append([_ms(t), "MEASURED", int(round(bb)), 2.0])
    stress = {**stamps, "maxStressLevel": max(v for _, v in stress_vals),
              "avgStressLevel": int(sum(v for _, v in stress_vals if v > 0) / max(1, sum(1 for _, v in stress_vals if v > 0))),
              "stressValueDescriptorsDTOList": [{"key": "timestamp", "index": 0}, {"key": "stressLevel", "index": 1}],
              "stressValuesArray": stress_vals,
              "bodyBatteryValueDescriptorsDTOList": [
                  {"bodyBatteryValueDescriptorIndex": 0, "bodyBatteryValueDescriptorKey": "timestamp"},
                  {"bodyBatteryValueDescriptorIndex": 1, "bodyBatteryValueDescriptorKey": "bodyBatteryStatus"},
                  {"bodyBatteryValueDescriptorIndex": 2, "bodyBatteryValueDescriptorKey": "bodyBatteryLevel"},
                  {"bodyBatteryValueDescriptorIndex": 3, "bodyBatteryValueDescriptorKey": "bodyBatteryVersion"}],
              "bodyBatteryValuesArray": bb_vals}

    for i in range(96):
        t = day0 + timedelta(minutes=15 * i)
        n = 0 if asleep(t) else (int(r.gauss(1900, 150)) if working(t) and s["kind"] != "cycling"
                                 else max(0, int(r.expovariate(1 / 140)) - 30))
        steps_rows.append({"startGMT": _g(t), "endGMT": _g(t + timedelta(minutes=15)), "steps": n,
                           "pushes": 0, "primaryActivityLevel": "sleeping" if asleep(t) else "active",
                           "activityLevelConstant": True})
    for i in range(720):
        t = day0 + timedelta(minutes=2 * i)
        v = s["resp"] + r.gauss(0, 0.5) if asleep(t) else (28 + r.gauss(0, 2) if working(t) else 15.5 + r.gauss(0, 0.9))
        resp_vals.append([_ms(t), round(v, 1)])
    respiration = {**stamps, "respirationValuesArray": resp_vals}

    # sleep that ENDS on day d (started the evening before)
    levels, t, totals = [], sleep_start, {0: 0, 1: 0, 2: 0, 3: 0}
    cycle = [1, 0, 1, 2]
    k = 0
    while t < sleep_end:
        stage = 3 if r.random() < 0.07 else cycle[k % 4]
        mins = {0: r.randint(15, 40), 1: r.randint(15, 45), 2: r.randint(10, 30), 3: r.randint(2, 9)}[stage]
        if stage == 0 and (t - sleep_start).seconds > 4.5 * 3600:
            stage, mins = 1, r.randint(15, 35)           # deep sleep is front-loaded
        e = min(sleep_end, t + timedelta(minutes=mins))
        levels.append({"startGMT": _g(t), "endGMT": _g(e), "activityLevel": float(stage)})
        totals[stage] += int((e - t).total_seconds())
        t, k = e, k + (stage != 3)
    readings, hv = [], s["hrv"]
    t = sleep_start + timedelta(minutes=5)
    while t < sleep_end:
        hv = 0.8 * hv + 0.2 * s["hrv"] + r.gauss(0, 4)
        readings.append({"hrvValue": int(round(max(15, hv))), "readingTimeGMT": _g(t),
                         "readingTimeLocal": _g(t + off)})
        t += timedelta(minutes=5)
    night_hrv = sum(x["hrvValue"] for x in readings) / max(1, len(readings))
    asleep_s = totals[0] + totals[1] + totals[2]
    score = int(max(35, min(98, 62 + (asleep_s / 3600 - 6.5) * 9 + (totals[0] / 3600 - 1) * 6 + r.gauss(0, 3))))
    sleep = {
        "dailySleepDTO": {
            "calendarDate": d.isoformat(), "sleepTimeSeconds": asleep_s,
            "sleepStartTimestampGMT": _ms(sleep_start), "sleepEndTimestampGMT": _ms(sleep_end),
            "sleepStartTimestampLocal": _ms(sleep_start + off), "sleepEndTimestampLocal": _ms(sleep_end + off),
            "deepSleepSeconds": totals[0], "lightSleepSeconds": totals[1],
            "remSleepSeconds": totals[2], "awakeSleepSeconds": totals[3],
            "averageRespirationValue": round(s["resp"], 1), "lowestRespirationValue": 11.0, "averageSpO2Value": 95.0,
            "avgSleepStress": 16.0, "sleepScores": {"overall": {"value": score, "qualifierKey": "GOOD"}},
        },
        "sleepLevels": levels,
        "hrvData": [{"value": x["hrvValue"], "startGMT": _ms(datetime.fromisoformat(x["readingTimeGMT"][:19]))}
                    for x in readings],
        "avgOvernightHrv": round(night_hrv, 1), "hrvStatus": "BALANCED",
        "restingHeartRate": int(round(s["rhr"])),
    }
    hrv = {"hrvSummary": {"calendarDate": d.isoformat(), "weeklyAvg": int(round(s["hrv"])),
                          "lastNightAvg": int(round(night_hrv)), "lastNight5MinHigh": max(x["hrvValue"] for x in readings),
                          "baseline": {"lowUpper": 36, "balancedLow": 40, "balancedUpper": 54, "markerValue": 0.4},
                          "status": "BALANCED", "feedbackPhrase": "HRV_BALANCED_2"},
           "hrvReadings": readings, "startTimestampGMT": _g(sleep_start), "endTimestampGMT": _g(sleep_end),
           "startTimestampLocal": _g(sleep_start + off), "endTimestampLocal": _g(sleep_end + off)}

    total_steps = sum(x["steps"] for x in steps_rows)
    levels_bb = [v[2] for v in bb_vals]
    summary = {
        "calendarDate": d.isoformat(), "totalSteps": total_steps, "totalDistanceMeters": int(total_steps * 0.78),
        "totalKilocalories": 2150.0 + total_steps * 0.04, "activeKilocalories": total_steps * 0.04,
        "restingHeartRate": heart["restingHeartRate"], "minHeartRate": heart["minHeartRate"],
        "maxHeartRate": heart["maxHeartRate"], "averageStressLevel": stress["avgStressLevel"],
        "maxStressLevel": stress["maxStressLevel"], "bodyBatteryHighestValue": max(levels_bb),
        "bodyBatteryLowestValue": min(levels_bb), "bodyBatteryChargedValue": 55, "bodyBatteryDrainedValue": 55,
        "moderateIntensityMinutes": 10 if s["workout"] else 0,
        "vigorousIntensityMinutes": s["workout_min"] - 10 if s["workout"] else 0,
        "floorsAscended": float(r.randint(2, 18)), "sedentarySeconds": 36000, "activeSeconds": 9000,
    }
    load = _load(p, d)
    return {
        "heart_rate": heart, "stress": stress, "steps": steps_rows, "respiration": respiration,
        "sleep": sleep, "hrv": hrv, "summary": summary,
        "max_metrics": [{"generic": {"calendarDate": d.isoformat(), "vo2MaxPreciseValue": round(s["vo2"], 1),
                                     "vo2MaxValue": float(round(s["vo2"]))}, "cycling": None}],
        "training_readiness": [{"calendarDate": d.isoformat(), "timestamp": _g(sleep_end),
                                "score": int(max(5, min(99, score - 12 + (night_hrv - 46)))), "level": "MODERATE"}],
        "training_status": {"mostRecentTrainingStatus": {"latestTrainingStatusData": {"3999": {
            "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
            "acuteTrainingLoadDTO": {"dailyTrainingLoadAcute": load[0], "dailyTrainingLoadChronic": load[1]}}}}},
    }


def _load(p: Person, d: date) -> tuple[int, int]:
    def one(k: int) -> float:
        s = p.day(d - timedelta(days=k))
        return s["workout_min"] * 2.6 if s["workout"] else 0.0
    return int(sum(one(k) for k in range(7))), int(sum(one(k) for k in range(28)) / 4)


def _activity(p: Person, d: date, tz, export: bool) -> dict | None:
    s = p.day(d)
    if not s["workout"]:
        return None
    start_local = datetime(d.year, d.month, d.day) + timedelta(hours=s["workout_start"])
    dur = s["workout_min"] * 60
    speed = {"running": 2.9, "cycling": 6.8, "hiking": 1.2, "walking": 1.5}[s["kind"]]
    aid = 9_000_000_000 + d.toordinal()
    if export:   # export units: ms, cm, cm
        return {"activityId": aid, "name": s['kind'].title(), "activityType": s["kind"],
                "startTimeLocal": _ms(start_local), "duration": dur * 1000.0, "distance": dur * speed * 100.0,
                "elevationGain": 9000.0, "avgHr": 142.0, "maxHr": 165.0, "calories": 2000.0}
    return {"activityId": aid, "activityName": s['kind'].title(),
            "activityType": {"typeId": 1, "typeKey": s["kind"]},
            "startTimeLocal": start_local.strftime("%Y-%m-%d %H:%M:%S"), "duration": float(dur),
            "distance": dur * speed, "elevationGain": 90.0, "averageHR": 142.0, "maxHR": 165.0,
            "calories": 480.0, "activityTrainingLoad": s["workout_min"] * 2.6}


def _export_zip(p: Person, path, start: date, end: date, tz) -> None:
    uds, sleeps, health, vo2, loads, acts = [], [], [], [], [], []
    d = start
    while d <= end:
        s = p.day(d)
        r = random.Random(d.toordinal() * 17)
        steps = int(max(1500, r.gauss(9200, 2600) + (4000 if s["workout"] else 0)))
        uds.append({
            "calendarDate": d.isoformat(), "totalSteps": steps, "totalDistanceMeters": int(steps * 0.78),
            "totalKilocalories": 2150.0 + steps * 0.04, "activeKilocalories": steps * 0.04,
            "restingHeartRate": int(round(s["rhr"])), "minHeartRate": int(s["rhr"]) - 4,
            "maxHeartRate": 165 if s["workout"] else 118, "moderateIntensityMinutes": 10 if s["workout"] else 0,
            "vigorousIntensityMinutes": s["workout_min"] - 10 if s["workout"] else 0,
            "floorsAscendedInMeters": r.randint(2, 18) * 3.048,
            "allDayStress": {"aggregatorList": [
                {"type": "TOTAL", "averageStressLevel": int(r.gauss(31, 5)), "maxStressLevel": 92},
                {"type": "AWAKE", "averageStressLevel": 40, "maxStressLevel": 92}]},
            "bodyBattery": {"chargedValue": 55, "drainedValue": 55, "bodyBatteryStatList": [
                {"bodyBatteryStatType": "HIGHEST", "statsValue": int(min(100, r.gauss(88, 8)))},
                {"bodyBatteryStatType": "LOWEST", "statsValue": int(max(5, r.gauss(24, 7)))}]},
        })
        midnight = datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        s0, s1 = midnight + timedelta(hours=s["bed"]), midnight + timedelta(hours=s["wake"])
        total = int((s1 - s0).total_seconds())
        awake = int(total * 0.06)
        deep, rem = int(total * r.uniform(0.13, 0.2)), int(total * r.uniform(0.17, 0.24))
        sleeps.append({"calendarDate": d.isoformat(), "sleepStartTimestampGMT": _g(s0),
                       "sleepEndTimestampGMT": _g(s1), "deepSleepSeconds": deep,
                       "lightSleepSeconds": total - awake - deep - rem, "remSleepSeconds": rem,
                       "awakeSleepSeconds": awake, "averageRespiration": round(s["resp"], 1), "lowestRespiration": 11.0,
                       "avgSleepStress": 16.2,
                       "sleepScores": {"overallScore": int(max(35, min(98, 62 + (total / 3600 - 7) * 9 + r.gauss(0, 4))))}})
        health.append({"calendarDate": d.isoformat(), "metrics": [
            {"type": "HRV", "value": round(s["hrv"], 1), "baselineLowerLimit": 40.0,
             "baselineUpperLimit": 54.0, "status": "IN_RANGE"},
            {"type": "HEART_RATE", "value": float(int(s["rhr"])), "status": "IN_RANGE"}]})
        if s["workout"] and s["kind"] == "running":
            vo2.append({"calendarDate": d.isoformat(), "sport": "RUNNING", "vo2MaxValue": round(s["vo2"], 1)})
        acute, chronic = _load(p, d)
        loads.append({"calendarDate": d.isoformat(), "dailyTrainingLoadAcute": acute,
                      "dailyTrainingLoadChronic": chronic, "acwrStatus": "OPTIMAL"})
        a = _activity(p, d, tz, export=True)
        if a:
            acts.append(a)
        d += timedelta(days=1)
    span = f"{start.isoformat()}_{end.isoformat()}"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"DI_CONNECT/DI-Connect-Aggregator/UDSFile_{span}.json", json.dumps(uds))
        z.writestr(f"DI_CONNECT/DI-Connect-Wellness/{span}_123456789_sleepData.json", json.dumps(sleeps))
        z.writestr(f"DI_CONNECT/DI-Connect-Wellness/{span}_123456789_healthStatusData.json", json.dumps(health))
        z.writestr(f"DI_CONNECT/DI-Connect-Metrics/MetricsMaxMetData_{span}_123456789.json", json.dumps(vo2))
        z.writestr(f"DI_CONNECT/DI-Connect-Metrics/MetricsAcuteTrainingLoad_{span}_123456789.json", json.dumps(loads))
        z.writestr("DI_CONNECT/DI-Connect-Fitness/demo@example.com_0_summarizedActivities.json",
                   json.dumps([{"summarizedActivitiesExport": acts}]))
        z.writestr("DI_CONNECT/DI-Connect-User/user_profile.json", json.dumps({"userName": "demo"}))


def build(days: int = 120, years: int = 3) -> None:
    cfg = config.load(demo=True)
    if cfg.home.exists():
        shutil.rmtree(cfg.home)
    cfg.home.mkdir(parents=True)
    end = date.today() - timedelta(days=1)
    start_minute = end - timedelta(days=days - 1)
    start_daily = end - timedelta(days=365 * years)
    onsets = tuple(end - timedelta(days=k) for k in (38, 310, 655) if k < 365 * years)
    p = Person(illnesses=onsets)
    with (cfg.home / "events.csv").open("w") as f:
        f.write("date,label\n" + "".join(f"{d},Simulated illness\n" for d in sorted(onsets)))

    export = cfg.home / "export.zip"
    _export_zip(p, export, start_daily, start_minute - timedelta(days=1), cfg.tz)
    print("Export import:", export_import.run(cfg, export))

    d, acts = start_minute, []
    while d <= end:
        for ep, doc in _api_day(p, d, cfg.tz).items():
            sync.write_raw(sync.raw_path(cfg, ep, d), doc)
        a = _activity(p, d, cfg.tz, export=False)
        if a:
            acts.append(a)
        d += timedelta(days=1)
    sync.write_raw(cfg.raw / "activities" / f"{start_minute}_{end}.json.gz", acts)
    print("API transform:", sync.transform(cfg, None))
    print("Published:", publish.run(cfg))
