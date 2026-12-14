"""FIT import: small hand-built FIT files go through Garmin's own decoder and into
a warehouse, so these tests cover the field names and the decoder options as
well as the rules. Run: python -m pytest tests -q"""
import io
import struct
import zipfile
from datetime import date, datetime

from garminlab import fit_decode as fd
from garminlab import fit_import, publish, store, workouts
from garminlab.config import Settings

BASE = {"enum": ("B", 0x00), "sint8": ("b", 0x01), "uint8": ("B", 0x02), "byte": ("B", 0x0D),
        "sint16": ("h", 0x83), "uint16": ("H", 0x84), "sint32": ("i", 0x85),
        "uint32": ("I", 0x86), "uint32z": ("I", 0x8C)}
CRC = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
       0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]


def crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        for nibble in (b & 0xF, b >> 4):
            tmp = CRC[crc & 0xF]
            crc = ((crc >> 4) & 0x0FFF) ^ tmp ^ CRC[nibble]
    return crc


def fit_file(messages) -> bytes:
    """A FIT file from [(global message number, [(field number, base type, value)])].
    A list as the value makes an array field. Every message carries its own
    definition, which is wasteful and valid."""
    body = b""
    for number, fields in messages:
        fields = [(f, t, v if isinstance(v, list) else [v]) for f, t, v in fields]
        body += struct.pack("<BBBHB", 0x40, 0, 0, number, len(fields))
        body += b"".join(struct.pack("<BBB", f, len(v) * struct.calcsize(BASE[t][0]), BASE[t][1])
                         for f, t, v in fields)
        body += b"\x00" + b"".join(struct.pack(f"<{len(v)}{BASE[t][0]}", *v) for _, t, v in fields)
    header = struct.pack("<BBHI4s", 14, 0x20, 2100, len(body), b".FIT")
    header += struct.pack("<H", crc16(header))
    return header + body + struct.pack("<H", crc16(header + body))


def f(unix: int) -> int:                 # Unix seconds -> FIT seconds
    return unix - fd.FIT_EPOCH


def unix(*ymdhm) -> int:
    return int((datetime(*ymdhm) - datetime(1970, 1, 1)).total_seconds())


def file_id(kind: int, created: int, serial: int = 111):
    return (0, [(0, "enum", kind), (1, "uint16", 1), (2, "uint16", 3889),
                (3, "uint32z", serial), (4, "uint32", f(created))])


T0 = unix(2026, 1, 10, 5, 0)             # midnight in New York (UTC-5)
WALK = (2 << 5) | 6                      # intensity 2, activity type 6 = walking


def monitoring_file() -> bytes:
    def hr(t, bpm):
        return (55, [(26, "uint16", f(t) & 0xFFFF), (27, "uint8", bpm)])

    def steps(t, total):                 # cycles are stored doubled (scale 2); 2 steps a cycle
        return (55, [(3, "uint32", total), (26, "uint16", f(t) & 0xFFFF), (24, "byte", WALK)])

    return fit_file([
        file_id(32, T0),
        (103, [(253, "uint32", f(T0)), (0, "uint32", f(T0 - 18000))]),          # monitoring_info
        (55, [(253, "uint32", f(T0)), (24, "byte", 8)]),                        # full timestamp
        hr(T0 + 60, 60), hr(T0 + 120, 62),
        steps(T0 + 600, 100), steps(T0 + 1500, 240),
        hr(T0 + 2000, 0),                                                       # 0 = no reading
        hr(T0 + 2040, 58),
        (55, [(253, "uint32", f(T0 + 86400)), (3, "uint32", 240), (5, "enum", 6), (29, "uint16", 1440)]),
        (227, [(0, "sint16", 30), (1, "uint32", f(T0 + 60)), (3, "sint8", 80)]),   # stress + Body Battery
        (227, [(0, "sint16", -2), (1, "uint32", f(T0 + 120)), (3, "sint8", 79)]),
        (297, [(253, "uint32", f(T0 + 60)), (0, "sint16", 1450)]),              # 14.5 breaths/min
    ])


S = unix(2026, 1, 10, 3, 0)              # asleep at 22:00 local on the 9th


def sleep_file(stop_after: int = 25200, created: int = 0) -> bytes:
    def level(t, lv):
        return (275, [(253, "uint32", f(t)), (0, "enum", lv)])

    return fit_file([
        file_id(49, created or S + stop_after + 600),
        (21, [(253, "uint32", f(S)), (0, "enum", 74), (1, "enum", 0), (3, "uint32", f(S - 18000))]),
        (21, [(253, "uint32", f(S + stop_after)), (0, "enum", 74), (1, "enum", 1),
              (3, "uint32", f(S + stop_after - 18000))]),
        level(S + 1800, 2), level(S + 5400, 3), level(S + stop_after, 4),      # light, deep, rem
    ])


def hrv_file() -> bytes:
    def ms(v):
        return int(v * 128)

    return fit_file([
        file_id(68, S + 26000),
        (162, [(253, "uint32", f(S)), (3, "uint32", f(S - 18000))]),            # timestamp_correlation
        (371, [(253, "uint32", f(S + 300)), (0, "uint16", ms(50))]),
        (371, [(253, "uint32", f(S + 600)), (0, "uint16", ms(54))]),
        (371, [(253, "uint32", f(S + 24900)), (0, "uint16", ms(49))]),          # just before waking
        (370, [(253, "uint32", f(S + 26000)), (0, "uint16", ms(45)), (1, "uint16", ms(52)),
               (2, "uint16", ms(70)), (3, "uint16", ms(39)), (4, "uint16", ms(41)),
               (5, "uint16", ms(52)), (6, "enum", 4)]),
    ])


def export_zip(path, files: dict) -> None:
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", inner.getvalue())


def test_peek_reads_type_serial_and_creation_time():
    head = fd.peek(monitoring_file()[:512])
    assert head == {"type": 32, "serial": 111, "created": T0}
    assert fd.peek(b"not a fit file at all") is None


def test_export_fit_files_reach_the_warehouse(tmp_path):
    src = tmp_path / "export.zip"
    export_zip(src, {"a_1.fit": monitoring_file(), "a_2.fit": sleep_file(), "a_3.fit": hrv_file(),
                     "a_4.fit": fit_file([file_id(44, T0)])})              # another kind: ignored
    assert fit_import.census(src) == {"monitoring": 1, "sleep": 1, "hrv": 1, "other": 1}
    cfg = Settings(home=tmp_path / "data", app_data=tmp_path / "app")
    report = fit_import.run(cfg, src, workers=0)
    assert report["files"] == {"monitoring": 1, "sleep": 1, "hrv": 1} and not report["errors"]

    con = store.connect(cfg.warehouse)
    day = date(2026, 1, 10)
    rows = con.execute("SELECT metric, ts_local, value FROM intraday WHERE date = ? "
                       "ORDER BY metric, ts_local", [day]).fetchall()
    got = {}
    for metric, ts, value in rows:
        got.setdefault(metric, []).append((ts.strftime("%d %H:%M"), value))
    assert got["hr"] == [("10 00:01", 60.0), ("10 00:02", 62.0), ("10 00:34", 58.0)]
    assert got["stress"] == [("10 00:01", 30.0)]                       # -2 means not measured
    assert got["body_battery"] == [("10 00:01", 80.0), ("10 00:02", 79.0)]
    assert got["respiration"] == [("10 00:01", 14.5)]
    # running totals 100 then 240 -> 100 and 140; the third quarter hour was logged but still
    assert got["steps"] == [("10 00:00", 100.0), ("10 00:15", 140.0), ("10 00:30", 0.0)]
    # the whole night is filed under the day it ended, the 10th
    assert got["hrv"] == [("09 22:05", 50.0), ("09 22:10", 54.0), ("10 04:55", 49.0)]

    stages = con.execute("SELECT date, start_local, end_local, stage FROM sleep_stages ORDER BY start_local").fetchall()
    assert [(d, a.strftime("%H:%M"), b.strftime("%H:%M"), s) for d, a, b, s in stages] == [
        (day, "22:00", "22:30", "light"), (day, "22:30", "23:30", "deep"), (day, "23:30", "05:00", "rem")]
    assert con.execute("SELECT hrv_night, hrv_weekly, hrv_base_low, hrv_base_high, hrv_status "
                       "FROM daily WHERE date = ?", [day]).fetchone() == (52.0, 45.0, 41.0, 52.0, "BALANCED")

    fit_import.run(cfg, src, workers=0)                                 # a second run changes nothing
    assert con.execute("SELECT count(*) FROM intraday").fetchone()[0] == len(rows)
    assert con.execute("SELECT count(*) FROM sleep_stages").fetchone()[0] == 3


def test_sixteen_bit_timestamps_roll_over():
    base = 0x4000FFF0                                                   # 16 s before the low bits wrap
    out = fd._monitoring({"monitoring_mesgs": [
        {"timestamp": base}, {"timestamp_16": 0xFFFA, "heart_rate": 61},
        {"timestamp_16": 0x0010, "heart_rate": 63}]})
    assert out["hr"] == [(base + 10 + fd.FIT_EPOCH, 61.0), (base + 32 + fd.FIT_EPOCH, 63.0)]


def test_local_time_follows_home_timezone_or_the_files_own_offset():
    winter, summer = unix(2026, 1, 10, 12, 0), unix(2026, 7, 10, 12, 0)
    assert fd.local_offsets([winter], "America/New_York", -18000) == [-18000]
    assert fd.local_offsets([summer], "America/New_York", None) == [-14400]
    assert fd.local_offsets([summer], "America/New_York", 7200) == [7200]      # a trip to Europe
    # the night the clocks go back: 05:30 UTC is still EDT, 06:30 UTC is EST
    change = [unix(2026, 11, 1, 5, 30), unix(2026, 11, 1, 6, 30)]
    assert fd.local_offsets(change, "America/New_York", -14400) == [-14400, -18000]


def _loaded(tmp_path, results):
    con = store.connect(tmp_path / "w.duckdb")
    loader = fit_import.Loader(con, "America/New_York")
    for r in results:
        loader.add(r)
    loader.finish()
    return con


def _steps(con):
    return [(t.strftime("%d %H:%M"), v) for t, v in con.execute(
        "SELECT ts_local, value FROM intraday WHERE metric = 'steps' AND value > 0 ORDER BY ts_local").fetchall()]


def test_step_totals_run_on_across_files_and_restart_each_day(tmp_path):
    def mon(name, readings, device=7):
        return {"name": name, "kind": "monitoring", "device": device, "offset": -18000,
                "steps": [(t, fd.WALKING, total) for t, total in readings]}

    noon = T0 + 12 * 3600
    con = _loaded(tmp_path, [
        mon("b", [(noon + 3600, 900)]),                 # second file of the day continues the total
        mon("a", [(noon, 500), (noon + 600, 700)]),
        mon("c", [(T0 + 86400 + 600, 950)]),            # next morning: higher than last night, still new
    ])
    assert _steps(con) == [("10 11:45", 500.0), ("10 12:00", 200.0), ("10 12:45", 200.0), ("11 00:00", 950.0)]


def test_two_watches_at_once_are_not_added_together(tmp_path):
    def mon(device, total):
        return {"name": str(device), "kind": "monitoring", "device": device, "offset": -18000,
                "hr": [(T0 + 600, 70.0)], "steps": [(T0 + 600, fd.WALKING, total)]}

    con = _loaded(tmp_path, [mon(1, 300), mon(2, 320)])
    assert _steps(con) == [("10 00:00", 320.0)]
    assert con.execute("SELECT count(*) FROM intraday WHERE metric = 'hr'").fetchone()[0] == 1


def test_a_later_longer_sleep_file_replaces_the_first(tmp_path):
    def night(created, stop):
        return {"name": str(created), "kind": "sleep", "offset": -18000, "created": created,
                "stages": [(S, S + 3600, "light"), (S + 3600, stop, "deep")]}

    con = _loaded(tmp_path, [night(S + 20000, S + 18000), night(S + 30000, S + 25200)])
    rows = con.execute("SELECT stage, epoch(end_utc) - epoch(start_utc) FROM sleep_stages ORDER BY start_utc").fetchall()
    assert rows == [("light", 3600.0), ("deep", 21600.0)]


def test_readings_with_a_faulty_clock_are_dropped(tmp_path):
    con = _loaded(tmp_path, [{"name": "x", "kind": "monitoring", "device": 1, "offset": None,
                              "hr": [(T0, 60.0), (unix(2031, 1, 1, 0, 0), 61.0), (unix(1995, 1, 1, 0, 0), 62.0)]}])
    assert con.execute("SELECT value FROM intraday WHERE metric = 'hr'").fetchall() == [(60.0,)]


# ----------------------------------------------------------------------- workouts
W0 = unix(2026, 1, 10, 13, 0)            # 08:00 in New York


def workout_file(start: int = W0, serial: int = 111) -> bytes:
    """A five-second run: four readings, one lap, and the watch's zone times."""
    def record(dt, hr, metres):
        return (20, [(253, "uint32", f(start + dt)),
                     (0, "sint32", round(36.0 / 180 * 2 ** 31)), (1, "sint32", round(-84.0 / 180 * 2 ** 31)),
                     (2, "uint16", (300 + 500) * 5), (3, "uint8", hr), (4, "uint8", 80),
                     (5, "uint32", metres * 100), (6, "uint16", 3000), (7, "uint16", 250)])

    return fit_file([
        file_id(4, start, serial),
        record(0, 120, 0), record(1, 122, 3), record(2, 124, 6), record(5, 130, 15),
        (19, [(253, "uint32", f(start + 5)), (2, "uint32", f(start)), (7, "uint32", 5000),      # lap
              (8, "uint32", 5000), (9, "uint32", 1500), (15, "uint8", 124), (16, "uint8", 130),
              (17, "uint8", 80)]),
        (216, [(253, "uint32", f(start + 5)), (0, "uint16", 18), (1, "uint16", 0),              # zones
               (2, "uint32", [1000, 2000, 2000, 0, 0, 0, 500]),
               (6, "uint8", [94, 112, 131, 150, 168, 187])]),
        (18, [(253, "uint32", f(start + 5)), (2, "uint32", f(start)), (5, "enum", 1), (6, "enum", 0),
              (7, "uint32", 5000), (8, "uint32", 5000), (9, "uint32", 1500),                    # session
              (16, "uint8", 124), (17, "uint8", 130), (22, "uint16", 2), (24, "uint8", 21)]),
        (34, [(253, "uint32", f(start + 5)), (5, "uint32", f(start + 5 - 18000)), (1, "uint16", 1)]),
    ])


def test_a_workout_recording_reaches_the_warehouse(tmp_path):
    src = tmp_path / "export.zip"
    export_zip(src, {"a_9.fit": workout_file()})
    assert fit_import.census(src) == {"workout": 1}
    cfg = Settings(home=tmp_path / "data", app_data=tmp_path / "app")
    con = store.connect(cfg.warehouse)
    store.upsert_activities(con, {77: {"activity_id": 77, "start_local": datetime(2026, 1, 10, 8, 0, 20),
                                       "date": date(2026, 1, 10), "type": "trail_running",
                                       "name": "Morning", "duration_s": 5.0, "distance_m": 15.0}})
    con.close()
    report = fit_import.run(cfg, src, workers=0)
    assert not report["errors"] and report["workouts"]["workouts"] == 1
    assert report["workouts"]["matched"] == 1

    con = store.connect(cfg.warehouse)
    row = con.execute("""SELECT start_local, date, activity_id, sport, timer_s, distance_m, avg_hr, max_hr,
                                ascent_m, aerobic_te, zone0_s, zone1_s, zone2_s, zone5_s, hr_zone_starts,
                                points, interval_s, has_gps FROM workouts""").fetchone()
    assert row == (datetime(2026, 1, 10, 8, 0), date(2026, 1, 10), 77, "running", 5.0, 15.0, 124.0, 130.0,
                   2.0, 2.1, 1.0, 2.0, 2.0, 0.5,      # time above the maximum counts as zone 5
                   "94,112,131,150,168,187", 4, 1.0, True)
    points = con.execute("""SELECT t, round(lat, 5), round(lon, 5), dist_m, speed, alt_m, hr, cadence, power
                            FROM workout_points ORDER BY t""").fetchall()
    assert points == [(0, 36.0, -84.0, 0.0, 3.0, 300.0, 120, 160.0, 250),      # 80 strides = 160 steps
                      (1, 36.0, -84.0, 3.0, 3.0, 300.0, 122, 160.0, 250),
                      (2, 36.0, -84.0, 6.0, 3.0, 300.0, 124, 160.0, 250),
                      (5, 36.0, -84.0, 15.0, 3.0, 300.0, 130, 160.0, 250)]
    assert con.execute("SELECT lap, start_s, timer_s, distance_m, avg_hr, cadence FROM workout_laps"
                       ).fetchall() == [(1, 0, 5.0, 15.0, 124.0, 160.0)]

    con.close()
    fit_import.run(cfg, src, workers=0)                                 # a second run changes nothing
    con = store.connect(cfg.warehouse)
    assert con.execute("SELECT (SELECT count(*) FROM workouts), (SELECT count(*) FROM workout_points), "
                       "(SELECT count(*) FROM workout_laps)").fetchone() == (1, 4, 1)
    con.close()

    meta = publish.run(cfg)                                             # and the app's files follow
    assert meta["rows"]["workouts"] == 1 and meta["rows"]["workout_points"] == 4
    import duckdb
    app = duckdb.connect()
    assert app.execute(f"SELECT id, type, name FROM '{cfg.app_data}/workouts.parquet'").fetchall() == [
        (1, "trail_running", "Morning")]
    zone = app.execute(f"SELECT zone_easy_min, zone_hard_min FROM '{cfg.app_data}/daily.parquet' "
                       "WHERE date = '2026-01-10'").fetchone()
    assert [round(z * 60, 1) for z in zone] == [4.0, 0.5]


def _recording(start, device=1, timer=600.0, distance=2000.0, zones=None):
    import numpy as np
    summary = {"sport": "cycling", "timer_s": timer, "elapsed_s": timer, "distance_m": distance,
               "points": 0, **({f"zone{i}_s": z for i, z in enumerate(zones)} if zones else {})}
    return {"name": "r", "kind": "workout", "device": device, "offset": -18000, "start": start,
            "summary": summary, "laps": [],
            "points": {"t": np.zeros(0, dtype=np.int64), **{c: np.zeros(0) for c in fd.POINT_COLS}}}


def _activity(con, key, start_local, duration=600.0, distance=2000.0):
    store.upsert_activities(con, {key: {"activity_id": key, "start_local": start_local,
                                        "duration_s": duration, "distance_m": distance}})


def test_workouts_pair_with_activities_by_start_or_by_time_and_distance(tmp_path):
    con = store.connect(tmp_path / "w.duckdb")
    _activity(con, 1, datetime(2026, 1, 10, 8, 1))                          # one minute apart
    _activity(con, 2, datetime(2026, 1, 12, 14, 0), 1234.0, 5678.0)         # six hours apart: travel
    _activity(con, 3, datetime(2026, 1, 14, 9, 0))                          # nothing like it recorded
    con.close()
    con = _loaded(tmp_path, [_recording(W0), _recording(W0 + 90, device=2),               # two watches
                             _recording(W0 + 2 * 86400, timer=1234.5, distance=5678.0),
                             _recording(W0 + 5 * 86400)])
    got = con.execute("SELECT epoch(start_utc) - ?, device, activity_id FROM workouts ORDER BY 1",
                      [W0]).fetchall()
    # the nearer of two watches takes the activity; the other stays unpaired
    assert got == [(0, 1, None), (90, 2, 1), (2 * 86400, 1, 2), (5 * 86400, 1, None)]


def test_two_watches_on_one_outing_count_zone_time_once(tmp_path):
    cfg = Settings(home=tmp_path, app_data=tmp_path / "app")
    con = store.connect(cfg.warehouse)
    loader = fit_import.Loader(con, cfg.timezone)
    for r in (_recording(W0, device=1, timer=600.0, zones=[0, 0, 0, 300, 300, 0]),
              _recording(W0 + 30, device=2, timer=500.0, zones=[0, 0, 0, 250, 250, 0]),
              _recording(W0 + 7200, device=1, timer=300.0, zones=[0, 120, 0, 0, 0, 60])):
        loader.add(r)
    loader.finish()
    con.close()
    publish.run(cfg)
    import duckdb
    assert duckdb.connect().execute(
        f"SELECT zone_easy_min, zone_hard_min FROM '{cfg.app_data}/daily.parquet'").fetchall() == [(7.0, 6.0)]


def test_workout_cadence_is_doubled_on_foot_but_not_on_a_bike():
    def trace(sport):
        return fd._workout({
            "session_mesgs": [{"start_time": 1000, "sport": sport, "total_timer_time": 2.0}],
            "record_mesgs": [{"timestamp": 1000, "cadence": 85, "fractional_cadence": 0.5},
                             {"timestamp": 1001, "heart_rate": 0, "position_lat": 0, "position_long": 0}],
            "lap_mesgs": [{"start_time": 1000, "avg_cadence": 85}]})

    run, ride = trace("running"), trace("cycling")
    assert run["points"]["cadence"][0] == 171.0 and run["laps"][0]["cadence"] == 170.0
    assert ride["points"]["cadence"][0] == 85.0 and ride["laps"][0]["cadence"] == 85.0
    # a heart rate of 0 and a position of 0, 0 are "no reading", not readings
    import math
    assert math.isnan(run["points"]["hr"][1]) and math.isnan(run["points"]["lat"][1])
    assert run["summary"]["has_gps"] is False and run["start"] == 1000 + fd.FIT_EPOCH
