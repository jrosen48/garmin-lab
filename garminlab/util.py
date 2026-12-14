"""Small helpers shared by the API and export parsers."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

UTC = timezone.utc


def first(d: dict | None, *keys: str) -> Any:
    """First non-null value among several possible key spellings."""
    if not isinstance(d, dict):
        return None
    for k in keys:
        v = d.get(k)
        if v is not None:
            return v
    return None


def num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def integer(v: Any) -> int | None:
    f = num(v)
    return None if f is None else int(round(f))


def find_key(obj: Any, key: str) -> Any:
    """Depth-first search for a key anywhere in nested JSON."""
    if isinstance(obj, dict):
        if obj.get(key) is not None:
            return obj[key]
        for v in obj.values():
            hit = find_key(v, key)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = find_key(v, key)
            if hit is not None:
                return hit
    return None


def to_utc(v: Any) -> datetime | None:
    """Garmin time -> naive UTC datetime. Accepts epoch ms/s or ISO-like strings."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        secs = v / 1000 if abs(v) > 1e11 else v
        return datetime.fromtimestamp(secs, UTC).replace(tzinfo=None)
    if isinstance(v, str):
        s = v.strip().rstrip("Z")
        if "." in s:                      # "2026-07-26T18:59:17.0"
            head, frac = s.split(".", 1)
            s = head + "." + (frac + "000000")[:6]
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is not None:
            dt = dt.astimezone(UTC).replace(tzinfo=None)
        return dt
    return None


def to_date(v: Any) -> date | None:
    if isinstance(v, str) and len(v) >= 10 and v[4] == "-" and v[7] == "-":
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return None
    if isinstance(v, dict):               # some exports nest {"date": "..."}
        return to_date(first(v, "date", "calendarDate"))
    dt = to_utc(v)
    return dt.date() if dt else None


class LocalClock:
    """UTC -> local wall-clock time for one Garmin calendar day.

    Garmin reports a single UTC offset per day. If that offset matches the home
    timezone we convert through the timezone (correct across DST changes);
    if it differs (travel) we trust Garmin's offset; if absent we fall back
    to the home timezone.
    """

    def __init__(self, tz: ZoneInfo, start_utc: datetime | None = None,
                 start_local: datetime | None = None):
        self.tz = tz
        self.fixed: timedelta | None = None
        if start_utc is not None and start_local is not None:
            offset = start_local - start_utc
            home = start_utc.replace(tzinfo=UTC).astimezone(tz).utcoffset()
            if home != offset and abs(offset) <= timedelta(hours=14):
                self.fixed = offset

    def __call__(self, ts_utc: datetime) -> datetime:
        if self.fixed is not None:
            return ts_utc + self.fixed
        return ts_utc.replace(tzinfo=UTC).astimezone(self.tz).replace(tzinfo=None)


def daterange(start: date, end: date) -> Iterable[date]:
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def records(doc: Any) -> list[dict]:
    """Export JSON is usually a list of dicts, sometimes wrapped one level."""
    if isinstance(doc, list):
        out: list[dict] = []
        for item in doc:
            if not isinstance(item, dict):
                continue
            inner = [v for v in item.values()
                     if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
            # unwrap [{"summarizedActivitiesExport": [...]}] but keep dated records
            if len(item) == 1 and inner:
                out.extend(inner[0])
            else:
                out.append(item)
        return out
    if isinstance(doc, dict):
        for v in doc.values():
            if isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                return v
        return [doc]
    return []
