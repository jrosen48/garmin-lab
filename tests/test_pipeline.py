"""Checks that do not need a Garmin account. Run: python -m pytest tests -q"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from garminlab import parse_api, store
from garminlab.util import LocalClock, records, to_date, to_utc

NY = ZoneInfo("America/New_York")


def test_time_formats():
    assert to_utc("2026-07-26T18:59:17.0") == datetime(2026, 7, 26, 18, 59, 17)
    assert to_utc(1785092357000) == datetime(2026, 7, 26, 18, 59, 17)
    assert to_utc("2026-07-26 18:59:17") == datetime(2026, 7, 26, 18, 59, 17)
    assert to_utc("not a time") is None
    assert to_date("2026-07-26") == date(2026, 7, 26)
    assert to_date({"date": "2026-07-26"}) == date(2026, 7, 26)


def test_local_clock_home_handles_dst():
    # 2026-11-01 is the autumn clock change in New York (EDT -> EST at 06:00 UTC)
    start_utc = datetime(2026, 11, 1, 4, 0)
    clock = LocalClock(NY, start_utc, start_utc - timedelta(hours=4))
    assert clock(datetime(2026, 11, 1, 5, 0)) == datetime(2026, 11, 1, 1, 0)    # EDT
    assert clock(datetime(2026, 11, 1, 12, 0)) == datetime(2026, 11, 1, 7, 0)   # EST


def test_local_clock_travel_uses_garmin_offset():
    start_utc = datetime(2026, 6, 10, 7, 0)                 # a day spent in Pacific time
    clock = LocalClock(NY, start_utc, start_utc - timedelta(hours=7))
    assert clock(datetime(2026, 6, 10, 19, 0)) == datetime(2026, 6, 10, 12, 0)


def test_records_unwraps_export_containers():
    assert len(records([{"summarizedActivitiesExport": [{"activityId": 1}, {"activityId": 2}]}])) == 2
    assert len(records([{"calendarDate": "2026-01-01", "metrics": [{"type": "HRV"}]}])) == 1


def test_parsers_tolerate_junk():
    b = parse_api.Batch(NY)
    d = date(2026, 1, 2)
    for ep in parse_api.ENDPOINTS:
        for junk in (None, {}, [], "x", {"heartRateValues": [[None, None], "bad"]}, [{"a": 1}]):
            parse_api.parse(b, ep, d, junk)
    assert b.points == {}


def test_stress_skips_unmeasured_and_reads_body_battery_column():
    b = parse_api.Batch(NY)
    d = date(2026, 1, 2)
    ms = 1767330000000
    parse_api.stress(b, d, {
        "stressValuesArray": [[ms, -2], [ms + 180000, 41]],
        "bodyBatteryValuesArray": [[ms, "MEASURED", 77, 2.0]],
    })
    values = {k[1]: v[1] for k, v in b.points.items()}
    assert values == {"stress": 41.0, "body_battery": 77.0}


def test_upsert_never_erases_with_nulls(tmp_path):
    con = store.connect(tmp_path / "w.duckdb")
    d = date(2026, 1, 2)
    store.upsert_daily(con, {d: {"date": d, "steps": 9000, "resting_hr": 52}})
    store.upsert_daily(con, {d: {"date": d, "steps": 9500}})          # resting_hr absent
    assert con.execute("SELECT steps, resting_hr FROM daily").fetchall() == [(9500, 52)]


def test_intraday_replace_is_idempotent(tmp_path):
    con = store.connect(tmp_path / "w.duckdb")
    d, t = date(2026, 1, 2), datetime(2026, 1, 2, 5, 0)
    for _ in range(2):
        store.replace_intraday(con, {(d, "hr", t): (t - timedelta(hours=5), 60.0)})
    assert con.execute("SELECT count(*) FROM intraday").fetchone()[0] == 1


# ---- research measures -------------------------------------------------------
import math

import numpy as np

from garminlab import research


def test_nightsignal_needs_two_consecutive_high_nights():
    base = [55, 56, 55, 54, 56, 55, 55, 56, 55, 55]
    rows = research.nightsignal(base + [60, 55, 60, 61, 58, 58, 55], window=0)
    levels = [r["level"] for r in rows[10:]]
    #  60 alone -> green; 60,61 -> red on the 2nd; then 58 (+3) after 61 and after 58 -> yellow
    assert levels == [0, 0, 0, 2, 1, 1, 0]
    assert rows[13]["baseline"] == 55 and rows[13]["delta"] == 6


def test_nightsignal_fills_one_missing_night_but_not_two():
    base = [55.0] * 10
    one_gap = research.nightsignal(base + [60, None, 60], window=0)
    assert one_gap[12]["level"] == 2          # 60, (filled 60), 60
    two_gaps = research.nightsignal(base + [60, None, None, 60], window=0)
    assert two_gaps[13]["level"] == 0


def test_nightsignal_no_alerts_before_baseline_exists():
    rows = research.nightsignal([50, 70, 70, 70], window=0)
    assert all(r["level"] == 0 and r["baseline"] is None for r in rows)


def test_robust_z_is_zero_at_median_and_scaled_by_mad():
    hist = [50, 52, 54, 50, 52, 54] * 3
    z = research.robust_z(hist + [52, 58], floor=0.1)
    assert z[18] == 0
    assert math.isclose(z[19], (58 - 52) / (1.4826 * 2), rel_tol=1e-9)


def _nights(bed_hours, start=None):
    from datetime import date, datetime, timedelta
    d0 = start or date(2026, 3, 2)
    dates = [d0 + timedelta(days=i) for i in range(len(bed_hours))]
    s = [datetime(d.year, d.month, d.day) + timedelta(hours=h) for d, h in zip(dates, bed_hours)]
    e = [x + timedelta(hours=8) for x in s]
    return dates, s, e


def test_sri_is_100_for_identical_nights_and_lower_when_shifted():
    dates, s, e = _nights([-1.0] * 10)
    assert research.sleep_regularity(dates, s, e)["sri_7"][-1] == 100
    dates, s, e = _nights([-1.0, 1.0] * 5)          # alternating 2-hour shift
    sri = research.sleep_regularity(dates, s, e)["sri_7"][-1]
    # 4 of 24 hours differ between adjacent days -> agreement 20/24
    assert math.isclose(sri, -100 + 200 * 20 / 24, abs_tol=0.5)


def test_social_jetlag_is_weekend_minus_weekday_midsleep():
    from datetime import date
    start = date(2026, 3, 2)                          # a Monday
    beds = []
    for i in range(28):
        weekend = (start + __import__('datetime').timedelta(days=i)).weekday() >= 5
        beds.append(0.5 if weekend else -1.0)
    dates, s, e = _nights(beds, start)
    out = research.sleep_regularity(dates, s, e)
    assert math.isclose(out["social_jetlag_28"][-1], 1.5, abs_tol=1e-9)
    assert math.isclose(out["midsleep_h"][0], 3.0)


def test_interdaily_stability_is_1_for_repeating_days():
    from datetime import date, timedelta
    day = np.array([0] * 7 + [500, 800, 300, 200, 900, 400, 100, 300, 700, 200, 600, 100] + [0] * 5, float)
    dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(7)]
    out = research.rest_activity(dates, {d: day for d in dates})
    assert math.isclose(out["is_7"][-1], 1.0)
    assert 0 < out["iv_7"][-1] < 2.5


def test_cosinor_recovers_known_rhythm():
    hours = np.arange(0, 24, 1 / 30)
    values = 70 + 12 * np.cos(2 * np.pi * (hours - 15) / 24)
    mesor, amp, peak = research.cosinor(hours, values)
    assert math.isclose(mesor, 70, abs_tol=1e-6) and math.isclose(amp, 12, abs_tol=1e-6)
    assert math.isclose(peak, 15, abs_tol=1e-6)


def test_hrv_zone_flags_a_sustained_drop():
    steady = [50.0, 52.0, 48.0, 51.0, 49.0] * 8
    out = research.hrv_normal_range(steady + [38.0] * 7)
    assert out["hrv_zone"][39] == 0 and out["hrv_zone"][-1] == -1
    assert out["hrv_low"][-1] < 50 < out["hrv_high"][-1]


# ---- export importer: shapes seen in a real archive ---------------------------
import json
import zipfile

import duckdb

from garminlab import export_import
from garminlab.config import Settings


def test_export_latest_record_of_the_day_wins_in_any_order():
    b = parse_api.Batch(NY)
    for ts, score, weekly in (("2026-12-13T14:09:42.0", 52, 30.0),      # afternoon, listed first
                              ("2026-12-13T08:20:38.0", 55, 31.0)):
        assert export_import._readiness(b, {"calendarDate": "2026-12-13", "timestamp": ts,
                                            "score": score, "hrvWeeklyAverage": weekly})
    row = b.daily[date(2026, 12, 13)]
    assert row["readiness"] == 52 and row["hrv_weekly"] == 30.0
    # older files give the date and the time as epoch milliseconds
    for ts, acute in ((1728058576000, 165), (1728019072000, 73)):
        assert export_import._training_load(b, {"calendarDate": 1728000000000, "timestamp": ts,
                                                "dailyTrainingLoadAcute": acute,
                                                "dailyTrainingLoadChronic": 219})
    assert b.daily[date(2024, 10, 4)]["load_acute"] == 165


def test_export_training_status_is_one_word_and_skips_no_status():
    b = parse_api.Batch(NY)
    assert export_import._training_status(b, {"calendarDate": "2025-01-15", "timestamp": "2025-01-15T12:33:36.0",
                                              "trainingStatus": "MAINTAINING",
                                              "trainingStatus2FeedbackPhrase": "MAINTAINING_2"})
    assert not export_import._training_status(b, {"calendarDate": "2025-01-15", "timestamp": "2025-01-15T20:00:00.0",
                                                  "trainingStatus": "NO_STATUS"})
    assert b.daily[date(2025, 1, 15)]["training_status"] == "MAINTAINING"
    assert parse_api.status_name("PRODUCTIVE_1") == "PRODUCTIVE"       # the API's phrase


def test_export_hrv_baseline_of_zero_means_not_formed_yet():
    b = parse_api.Batch(NY)
    export_import._health_status(b, {"calendarDate": "2026-09-03", "metrics": [
        {"type": "HRV", "value": 46.0, "baselineUpperLimit": 0.0, "baselineLowerLimit": 0.0,
         "status": "ONBOARDING"}]})
    row = b.daily[date(2026, 9, 3)]
    assert row["hrv_night"] == 46.0 and "hrv_base_low" not in row and "hrv_base_high" not in row


def test_export_activity_keeps_timer_time_and_moving_time():
    b = parse_api.Batch(NY)
    export_import._activity(b, {"activityId": 7, "activityType": "running", "startTimeLocal": 1796562273000.0,
                                "duration": 3974875.9, "movingDuration": 2180000.0, "distance": 486197.0})
    a = b.activities[7]
    assert round(a["duration_s"]) == 3975 and a["moving_s"] == 2180.0 and round(a["distance_m"]) == 4862


def test_export_run_reads_older_vo2max_and_training_history(tmp_path):
    src = tmp_path / "export.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("DI_CONNECT/DI-Connect-Metrics/ActivityVo2Max_20180621_20180929_1234567.json", json.dumps([
            {"calendarDate": "2018-07-01", "timestampGmt": "2018-07-01T20:09:03.0", "sport": "RUNNING",
             "subSport": "GENERIC", "vo2MaxValue": 53.0}]))
        z.writestr("DI_CONNECT/DI-Connect-Metrics/TrainingHistory_20230215_20230526_1234567.json", json.dumps([
            {"calendarDate": "2023-05-26", "timestamp": "2023-05-27T03:37:19.0", "trainingStatus": "RECOVERY"},
            {"calendarDate": "2023-05-26", "timestamp": "2023-05-26T11:00:00.0", "trainingStatus": "PRODUCTIVE"}]))
    cfg = Settings(home=tmp_path / "data", app_data=tmp_path / "app")
    report = export_import.run(cfg, src)
    assert report["vo2max"]["parsed"] == 1 and report["training_status"]["parsed"] == 2
    con = store.connect(cfg.warehouse)
    assert con.execute("SELECT date, vo2max, training_status FROM daily ORDER BY date").fetchall() == [
        (date(2018, 7, 1), 53.0, None), (date(2023, 5, 26), None, "RECOVERY")]


def test_connect_adds_columns_missing_from_an_older_warehouse(tmp_path):
    path = tmp_path / "w.duckdb"
    old = duckdb.connect(str(path))
    old.execute("CREATE TABLE activities (activity_id BIGINT PRIMARY KEY, name VARCHAR)")
    old.execute("INSERT INTO activities VALUES (1, 'kept')")
    old.close()
    con = store.connect(path)
    store.upsert_activities(con, {2: {"activity_id": 2, "moving_s": 60.0}})
    assert con.execute("SELECT activity_id, name, moving_s FROM activities ORDER BY 1").fetchall() == [
        (1, "kept", None), (2, None, 60.0)]
