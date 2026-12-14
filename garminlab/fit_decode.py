"""Read the FIT files found inside Garmin's account export.

Four kinds of file matter here (the number is the FIT file type in the header):

  32  monitoring  the watch's round-the-clock log: heart rate, steps, stress,
                  Body Battery and breathing rate
  49  sleep       one per night: sleep stages
  68  hrv         one per night: 5-minute HRV readings and the nightly summary
   4  workout     one per recorded activity: the trace (position, heart rate,
                  speed, elevation, cadence, power), laps and time in zones

Everything is returned in plain Unix seconds (UTC) so the result can be passed
between processes cheaply. `fit_import` turns it into warehouse rows.

Field notes, from decoding a real export rather than from Garmin's documentation:
- Heart-rate records carry only a 16-bit timestamp, which is rebuilt against the
  last full timestamp in the file.
- Steps arrive as a running total of "cycles" (two steps each) per activity type.
- Body Battery is not named in the FIT profile. It is field 3 of the stress
  message: its daily high and low equal the export's JSON on 98% of days.
- A sleep-level record marks the END of a stage. The first stage starts at the
  "sleep started" event. Read this way the stage totals equal the JSON's; read
  the other way (record = start) they do not.
- In a workout, a run's cadence counts one foot (doubled here to steps a minute).
- A workout's time-in-zone list starts with the time spent below zone 1, and each
  "high boundary" is the first heart rate of the next zone, not the last of its
  own. Recounting 1,111 one-second traces this way puts 99.9% of the time in the
  zone the watch put it in; counting the boundary into its own zone misplaces 5%.
"""
from __future__ import annotations

import math
import struct
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

FIT_EPOCH = 631065600          # FIT counts seconds from 1989-12-31 00:00 UTC
MONITORING, SLEEP, HRV, WORKOUT = 32, 49, 68, 4
KINDS = {MONITORING: "monitoring", SLEEP: "sleep", HRV: "hrv", WORKOUT: "workout"}

WALKING, RUNNING = 6, 1        # activity types whose cycles are steps
STAGES = {1: "awake", 2: "light", 3: "deep", 4: "rem"}        # 0 = unmeasurable
HRV_STATUS = {1: "POOR", 2: "LOW", 3: "UNBALANCED", 4: "BALANCED"}
SLEEP_EVENT = 74               # event number Garmin uses for sleep start / stop
UTC = timezone.utc


def peek(head: bytes) -> dict | None:
    """File type, device serial and creation time from the first bytes of a FIT
    file, without decoding it. None if this is not a FIT file."""
    try:
        if len(head) < 14 or head[8:12] != b".FIT":
            return None
        p = head[0]
        header = head[p]
        if not header & 0x40:                       # first record must define file_id
            return None
        e = ">" if head[p + 2] else "<"
        if struct.unpack(e + "H", head[p + 3:p + 5])[0] != 0:
            return None
        n = head[p + 5]
        fields = [tuple(head[p + 6 + 3 * i:p + 9 + 3 * i]) for i in range(n)]
        p += 6 + 3 * n
        if header & 0x20:
            p += 1 + 3 * head[p]
        p += 1
        out: dict = {"type": None, "serial": None, "created": None}
        for num, size, _base in fields:
            raw = head[p:p + size]
            p += size
            if len(raw) < size:
                break
            if num == 0:
                out["type"] = raw[0]
            elif num == 3 and size == 4:
                out["serial"] = struct.unpack(e + "I", raw)[0]
            elif num == 4 and size == 4:
                created = struct.unpack(e + "I", raw)[0]
                out["created"] = created + FIT_EPOCH if 0 < created < 0xFFFFFFFF else None
        return out
    except (IndexError, struct.error):
        return None


def local_offsets(ts: list[int], tz_name: str, garmin_offset: int | None) -> list[int]:
    """Seconds to add to each UTC time to get local wall-clock time.

    The same rule as util.LocalClock: if the file's own UTC offset matches the
    home timezone, convert through the timezone (right across a clock change);
    if it differs (travel), trust the file; if the file has none, use home.
    """
    if not ts:
        return []
    tz = ZoneInfo(tz_name)

    def home(t: int) -> int:
        return int(datetime.fromtimestamp(t, UTC).astimezone(tz).utcoffset().total_seconds())

    first, last = home(min(ts)), home(max(ts))
    if garmin_offset is not None and garmin_offset != first and abs(garmin_offset) <= 14 * 3600:
        return [garmin_offset] * len(ts)
    if first == last:
        return [first] * len(ts)
    return [home(t) for t in ts]                    # the two days a year the clocks change


def _unix(v) -> int | None:
    return int(v) + FIT_EPOCH if isinstance(v, (int, float)) and 0 < v < 0xFFFFFFFF else None


def _activity_type(m: dict) -> int | None:
    t = m.get("activity_type")
    if isinstance(t, int):
        return t
    packed = m.get("current_activity_type_intensity")
    return packed & 0x1F if isinstance(packed, int) else None


def _monitoring(msgs: dict) -> dict:
    hr, steps, stress, battery, resp = [], [], [], [], []
    info = (msgs.get("monitoring_info_mesgs") or [{}])[0]
    t0, l0 = info.get("timestamp"), info.get("local_timestamp")
    offset = int(l0 - t0) if isinstance(t0, int) and isinstance(l0, int) else None

    clock = None                                    # last full timestamp, in FIT seconds
    for m in msgs.get("monitoring_mesgs") or []:
        full, short = m.get("timestamp"), m.get("timestamp_16")
        if isinstance(full, int):
            clock = full
        elif isinstance(short, int) and clock is not None:
            clock += (short - (clock & 0xFFFF)) & 0xFFFF
        else:
            continue
        beat = m.get("heart_rate")
        if isinstance(beat, int) and 20 <= beat <= 250:
            hr.append((clock + FIT_EPOCH, float(beat)))
        cycles = m.get("cycles")
        # the end-of-file summary rows (with duration_min) repeat the running total
        if isinstance(cycles, (int, float)) and "duration_min" not in m:
            kind = _activity_type(m)
            if kind in (WALKING, RUNNING):
                steps.append((clock + FIT_EPOCH, kind, float(cycles) * 2))
    for m in msgs.get("stress_level_mesgs") or []:
        t = _unix(m.get("stress_level_time"))
        if t is None:
            continue
        level, bb = m.get("stress_level_value"), m.get(3)
        if isinstance(level, int) and 0 <= level <= 100:      # negatives mean "not measured"
            stress.append((t, float(level)))
        if isinstance(bb, int) and 0 <= bb <= 100:
            battery.append((t, float(bb)))
    for m in msgs.get("respiration_rate_mesgs") or []:
        t, rate = _unix(m.get("timestamp")), m.get("respiration_rate")
        if t is not None and isinstance(rate, (int, float)) and 0 < rate < 100:
            resp.append((t, float(rate)))
    return {"offset": offset, "hr": hr, "steps": steps, "stress": stress,
            "body_battery": battery, "respiration": resp}


def _sleep(msgs: dict) -> dict:
    start = stop = offset = None
    for ev in msgs.get("event_mesgs") or []:
        if ev.get("event") != SLEEP_EVENT:
            continue
        t, local = ev.get("timestamp"), ev.get("data")
        if ev.get("event_type") in (0, "start"):
            start = _unix(t)
            if isinstance(t, int) and isinstance(local, int):
                offset = local - t                  # the event's data is the local time
        elif ev.get("event_type") in (1, "stop"):
            stop = _unix(t)
    levels = [(_unix(m.get("timestamp")), m.get("sleep_level"))
              for m in msgs.get("sleep_level_mesgs") or []]
    levels = sorted((t, lv) for t, lv in levels if t is not None and isinstance(lv, int))
    stages = []
    began = start                                   # without a start event the first
    for t, level in levels:                         # stage's beginning is unknown: skip it
        if began is not None and t > began and level in STAGES:
            stages.append((began, t, STAGES[level]))
        began = t
    return {"offset": offset, "stages": stages, "start": start,
            "stop": stop or (levels[-1][0] if levels else None)}


def _hrv(msgs: dict) -> dict:
    offset = None
    for c in msgs.get("timestamp_correlation_mesgs") or []:
        t, local = c.get("timestamp"), c.get("local_timestamp")
        if isinstance(t, int) and isinstance(local, int):
            offset = local - t
            break
    values = []
    for m in msgs.get("hrv_value_mesgs") or []:
        t, v = _unix(m.get("timestamp")), m.get("value")
        if t is not None and isinstance(v, (int, float)) and 0 < v < 400:
            values.append((t, float(v)))
    s = (msgs.get("hrv_status_summary_mesgs") or [{}])[0]

    def ms(key: str) -> float | None:
        v = s.get(key)
        return float(v) if isinstance(v, (int, float)) and 0 < v < 400 else None

    summary = {"hrv_night": ms("last_night_average"), "hrv_weekly": ms("weekly_average"),
               "hrv_base_low": ms("baseline_balanced_lower"),
               "hrv_base_high": ms("baseline_balanced_upper"),
               "hrv_status": HRV_STATUS.get(s.get("status"))}
    return {"offset": offset, "hrv": sorted(values), "summary": summary}


# ----------------------------------------------------------------------- workouts
SEMICIRCLE = 180.0 / 2 ** 31   # FIT stores positions as 2^31 semicircles per 180 degrees
POINT_COLS = ("lat", "lon", "dist_m", "speed", "alt_m", "hr", "cadence", "power", "temp_c")


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _pick(m: dict, *keys: str) -> float | None:
    for key in keys:
        v = _num(m.get(key))
        if v is not None:
            return v
    return None


def _name(v) -> str | None:
    return v if isinstance(v, str) else None if v is None else str(v)


def _workout(msgs: dict) -> dict:
    """One recorded activity: summary, laps, time in heart-rate zones and the trace.

    A file normally holds one session; a multisport recording holds several and
    is stored as one workout with its sessions added up.
    """
    import numpy as np

    sessions = [s for s in msgs.get("session_mesgs") or [] if isinstance(s.get("start_time"), int)]
    records = [r for r in msgs.get("record_mesgs") or [] if isinstance(r.get("timestamp"), int)]
    starts = [s["start_time"] for s in sessions] or [r["timestamp"] for r in records[:1]]
    if not starts:
        return {"start": None}
    start = min(starts)

    act = (msgs.get("activity_mesgs") or [{}])[0]
    t0, l0 = act.get("timestamp"), act.get("local_timestamp")
    offset = int(l0 - t0) if isinstance(t0, int) and isinstance(l0, int) else None

    def total(key: str) -> float | None:
        vals = [v for v in (_num(s.get(key)) for s in sessions) if v is not None]
        return sum(vals) if vals else None

    def highest(key: str) -> float | None:
        vals = [v for v in (_num(s.get(key)) for s in sessions) if v is not None]
        return max(vals) if vals else None

    def average(key: str) -> float | None:        # weighted by each session's timer time
        pairs = [(_num(s.get(key)), _num(s.get("total_timer_time")) or 0.0) for s in sessions]
        pairs = [(v, w) for v, w in pairs if v is not None]
        if not pairs:
            return None
        weight = sum(w for _, w in pairs)
        return sum(v * w for v, w in pairs) / weight if weight > 0 else pairs[0][0]

    sessions.sort(key=lambda s: s["start_time"])
    sports = [_name(s.get("sport")) for s in sessions]
    sport = sports[0] if sports else None

    def on_foot(t: int) -> bool:                  # which session a moment falls in
        current = sport
        for s, name in zip(sessions, sports):
            if s["start_time"] <= t:
                current = name
        return current != "cycling"
    summary = {
        "sport": "multisport" if len(set(sports)) > 1 else sport,
        "sub_sport": _name(sessions[0].get("sub_sport")) if len(sessions) == 1 else None,
        "timer_s": total("total_timer_time"), "elapsed_s": total("total_elapsed_time"),
        "distance_m": total("total_distance"),
        "ascent_m": total("total_ascent"), "descent_m": total("total_descent"),
        "avg_hr": average("avg_heart_rate"), "max_hr": highest("max_heart_rate"),
        "avg_power": average("avg_power"), "norm_power": average("normalized_power"),
        "kcal": total("total_calories"),
        "aerobic_te": highest("total_training_effect"),
        "anaerobic_te": highest("total_anaerobic_training_effect"),
        "load": total("training_load_peak"),
    }

    # Time in heart-rate zones as the watch counted it: [below zone 1, zones 1-5, above].
    # The boundaries are where zones 1-5 begin, then the maximum heart rate.
    zones = [z for z in msgs.get("time_in_zone_mesgs") or [] if isinstance(z.get("time_in_hr_zone"), list)]
    whole = [z for z in zones if z.get("reference_mesg") in ("session", 18)]
    whole = whole or [z for z in zones if z.get("reference_mesg") in ("lap", 19)]
    if whole:
        secs = [0.0] * 6
        for z in whole:
            for i, v in enumerate(z["time_in_hr_zone"][:7]):
                secs[min(i, 5)] += _num(v) or 0.0
        begins = [int(b) for b in (whole[0].get("hr_zone_high_boundary") or [])[:6] if _num(b)]
        summary.update({f"zone{i}_s": secs[i] for i in range(6)})
        summary["hr_zone_starts"] = ",".join(map(str, begins)) or None

    laps = []
    for lap in msgs.get("lap_mesgs") or []:
        began = lap.get("start_time")
        if not isinstance(began, int):
            continue
        cadence = _pick(lap, "avg_running_cadence", "avg_cadence")
        if cadence is not None and on_foot(began):
            cadence = (cadence + (_num(lap.get("avg_fractional_cadence")) or 0.0)) * 2
        laps.append({
            "start_s": began - start, "timer_s": _num(lap.get("total_timer_time")),
            "elapsed_s": _num(lap.get("total_elapsed_time")),
            "distance_m": _num(lap.get("total_distance")),
            "avg_hr": _num(lap.get("avg_heart_rate")), "max_hr": _num(lap.get("max_heart_rate")),
            "avg_speed": _pick(lap, "enhanced_avg_speed", "avg_speed"),
            "ascent_m": _num(lap.get("total_ascent")), "descent_m": _num(lap.get("total_descent")),
            "avg_power": _num(lap.get("avg_power")), "cadence": cadence})
    laps.sort(key=lambda lap: lap["start_s"])

    # The trace. A later record at the same second replaces the earlier one.
    by_time = {r["timestamp"]: r for r in records if 0 <= r["timestamp"] - start <= 7 * 86400}
    times = sorted(by_time)
    rows = [by_time[t] for t in times]
    n = len(rows)

    def column(*keys: str, low: float = -math.inf, high: float = math.inf):
        out = np.full(n, np.nan)
        for i, r in enumerate(rows):
            v = _pick(r, *keys)
            if v is not None and low <= v <= high:
                out[i] = v
        return out

    lat = column("position_lat") * SEMICIRCLE
    lon = column("position_long") * SEMICIRCLE
    bad = ~((np.abs(lat) <= 90) & (np.abs(lon) <= 180)) | ((lat == 0) & (lon == 0))
    lat[bad] = np.nan
    lon[bad] = np.nan
    cadence = column("cadence", high=254)
    feet = np.fromiter((on_foot(t) for t in times), dtype=bool, count=n)
    cadence[feet] = ((cadence + np.nan_to_num(column("fractional_cadence"))) * 2)[feet]
    points = {
        "t": np.asarray(times, dtype=np.int64) - start,
        "lat": lat, "lon": lon,
        "dist_m": column("distance", low=0),
        "speed": column("enhanced_speed", "speed", low=0, high=60),
        "alt_m": column("enhanced_altitude", "altitude", low=-500, high=9000),
        "hr": column("heart_rate", low=20, high=250),
        "cadence": cadence,
        "power": column("power", low=0, high=3000),
        "temp_c": column("temperature", low=-60, high=70),
    }
    gaps = np.diff(points["t"])
    summary["points"] = n
    summary["interval_s"] = float(np.median(gaps)) if n > 1 else None
    summary["has_gps"] = bool(np.isfinite(lat).sum() >= 2)
    return {"offset": offset, "start": start + FIT_EPOCH, "summary": summary,
            "laps": laps, "points": points}


def decode(job: tuple[str, bytes]) -> dict:
    """Decode one FIT file. Never raises: a file that cannot be read comes back
    with an "error" so one bad file does not stop an import of thousands."""
    name, data = job
    out: dict = {"name": name, "kind": None}
    try:
        from garmin_fit_sdk import Decoder, Stream

        head = peek(data[:512]) or {}
        out["kind"] = KINDS.get(head.get("type"))
        out["device"] = head.get("serial") or 0
        out["created"] = head.get("created")
        if out["kind"] is None:
            return out
        decoder = Decoder(Stream.from_byte_array(bytearray(data)))
        if out["kind"] == "workout":
            # names for sports, and the "enhanced" speed and altitude old watches lack
            msgs, errors = decoder.read(convert_datetimes_to_dates=False)
            ident = (msgs.get("file_id_mesgs") or [{}])[0]
            out["device_name"] = _name(ident.get("garmin_product") or ident.get("product"))
        else:
            msgs, errors = decoder.read(
                convert_datetimes_to_dates=False, convert_types_to_strings=False,
                expand_sub_fields=False, expand_components=False, merge_heart_rates=False)
        if errors and not msgs:
            out["error"] = str(errors[0])
            return out
        read = {"monitoring": _monitoring, "sleep": _sleep, "hrv": _hrv, "workout": _workout}
        out.update(read[out["kind"]](msgs))
    except Exception as e:  # noqa: BLE001 (third-party decoder; report, do not crash)
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def as_utc(t: int) -> datetime:
    """Unix seconds -> naive UTC datetime, the form the warehouse stores."""
    return datetime(1970, 1, 1) + timedelta(seconds=t)
