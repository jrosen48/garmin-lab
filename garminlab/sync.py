"""Pull data from Garmin Connect into the raw cache, then into the warehouse.

Design: every response is saved untouched as gzipped JSON under raw/. Parsing is
a separate, repeatable step, so nothing is lost if Garmin changes a field name.
The run is resumable: days already cached are skipped (except the most recent
few, which Garmin keeps revising).
"""
from __future__ import annotations

import gzip
import json
import os
import random
import time
from datetime import date, timedelta
from getpass import getpass
from pathlib import Path

from . import parse_api, store
from .config import Settings
from .util import daterange


# ------------------------------------------------------------------ raw cache
def raw_path(cfg: Settings, endpoint: str, d: date) -> Path:
    return cfg.raw / endpoint / f"{d.year}" / f"{d.isoformat()}.json.gz"


def write_raw(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(doc, f)
    tmp.replace(path)


def read_raw(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------- login
def login(cfg: Settings):
    """Log in with saved tokens; fall back to email/password (+ MFA prompt)."""
    from garminconnect import Garmin, GarminConnectTooManyRequestsError

    tokens = str(Path(cfg.tokens).expanduser())
    try:
        client = Garmin()
        client.login(tokens)
        return client
    except GarminConnectTooManyRequestsError as e:
        raise Stop(f"Garmin is rate-limiting logins (429). Wait an hour or more: {e}")
    except Exception:  # no tokens yet, or they were rejected
        pass
    email = os.environ.get("GARMIN_EMAIL") or input("Garmin email: ")
    password = os.environ.get("GARMIN_PASSWORD") or getpass("Garmin password: ")
    client = Garmin(email, password, prompt_mfa=lambda: input("MFA code: "))
    client.login(tokens)
    return client


# ---------------------------------------------------------------------- fetch
class Stop(Exception):
    """Raised to end a run cleanly (rate limit or auth failure)."""


def _call(client, method: str, arg: str, pause: float):
    from garminconnect import (GarminConnectAuthenticationError,
                               GarminConnectConnectionError,
                               GarminConnectTooManyRequestsError)
    for attempt in range(3):
        time.sleep(pause * (0.7 + 0.6 * random.random()))
        try:
            return True, getattr(client, method)(arg)
        except GarminConnectTooManyRequestsError as e:
            raise Stop(f"Garmin is rate-limiting (429). Stop for now and re-run later: {e}")
        except GarminConnectAuthenticationError as e:
            raise Stop(f"Login was rejected; delete the token folder and log in again: {e}")
        except GarminConnectConnectionError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404 or "404" in str(e) or "No " in str(e):
                return True, None                # no data for this day
            time.sleep(5 * (attempt + 1))
        except Exception:                        # unexpected shape/timeouts
            time.sleep(5 * (attempt + 1))
    return False, None


def fetch(cfg: Settings, start: date, end: date, what: str = "all",
          newest_first: bool = True, force: bool = False) -> list[date]:
    """Download missing days in [start, end]. Returns the days that changed."""
    endpoints = {"all": parse_api.ENDPOINTS, "intraday": parse_api.INTRADAY,
                 "daily": parse_api.DAILY}[what]
    today = date.today()
    days = list(daterange(start, min(end, today)))
    if newest_first:
        days.reverse()
    todo = []
    for d in days:
        fresh = (today - d).days < cfg.refresh_days
        need = [ep for ep in endpoints
                if force or fresh or not raw_path(cfg, ep, d).exists()]
        if need:
            todo.append((d, need))
    if not todo:
        print("Nothing to download; the raw cache already covers that range.")
        return []
    n_req = sum(len(n) for _, n in todo)
    print(f"{len(todo)} days, {n_req} requests, about "
          f"{n_req * (cfg.request_pause + 0.4) / 60:.0f} min. Ctrl-C is safe; re-run to resume.")
    changed: list[date] = []
    try:
        client = login(cfg)
        for i, (d, need) in enumerate(todo, 1):
            for ep in need:
                ok, doc = _call(client, endpoints[ep][0], d.isoformat(), cfg.request_pause)
                if ok:
                    write_raw(raw_path(cfg, ep, d), doc)
            changed.append(d)
            if i % 10 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)} days  (latest: {d})", flush=True)
        if what != "intraday":
            ok, acts = _activities(client, start, end, cfg.request_pause)
            if ok:
                write_raw(cfg.raw / "activities" / f"{start}_{end}.json.gz", acts)
    except Stop as e:
        print(f"\nStopped early: {e}")
    except KeyboardInterrupt:
        print("\nInterrupted; what was downloaded is saved.")
    return changed


def _activities(client, start: date, end: date, pause: float):
    time.sleep(pause)
    try:
        return True, client.get_activities_by_date(start.isoformat(), end.isoformat())
    except Exception as e:  # activities are a nice-to-have; never fail the run
        print(f"  (activities not fetched: {e})")
        return False, None


# ------------------------------------------------------------------ transform
def transform(cfg: Settings, days: list[date] | None = None) -> dict[str, int]:
    """Parse raw files into the warehouse. days=None rebuilds from everything.

    Works one calendar month at a time so a ten-year rebuild stays small in memory.
    """
    wanted = set(days) if days is not None else None
    months: dict[str, list[tuple[str, date, Path]]] = {}
    for ep in parse_api.ENDPOINTS:
        for path in (cfg.raw / ep).glob("*/*.json.gz"):
            d = date.fromisoformat(path.name[:10])
            if wanted is None or d in wanted:
                months.setdefault(path.name[:7], []).append((ep, d, path))
    con = store.connect(cfg.warehouse)
    counts = {"raw files": 0, "daily rows": 0, "sleep nights": 0,
              "intraday points": 0, "sleep stage segments": 0, "activities": 0}
    for month in sorted(months):
        batch = parse_api.Batch(cfg.tz)
        for ep, d, path in sorted(months[month], key=lambda t: (t[1], t[0])):
            parse_api.parse(batch, ep, d, read_raw(path))
        counts["raw files"] += len(months[month])
        counts["daily rows"] += store.upsert_daily(con, batch.daily)
        counts["sleep nights"] += store.upsert_sleep(con, batch.sleep)
        counts["intraday points"] += store.replace_intraday(con, batch.points)
        counts["sleep stage segments"] += store.replace_stages(con, batch.stages)
    batch = parse_api.Batch(cfg.tz)
    for path in sorted((cfg.raw / "activities").glob("*.json.gz")):
        parse_api.parse(batch, "activities", None, read_raw(path))
    counts["activities"] = store.upsert_activities(con, batch.activities)
    con.close()
    return counts


def default_start(cfg: Settings) -> date:
    """Day after the newest cached day, or 30 days back on a first run."""
    newest = None
    for path in (cfg.raw / "heart_rate").glob("*/*.json.gz"):
        d = date.fromisoformat(path.name[:10])
        newest = d if newest is None or d > newest else newest
    if newest is None:
        return date.today() - timedelta(days=30)
    return min(newest, date.today() - timedelta(days=cfg.refresh_days))
