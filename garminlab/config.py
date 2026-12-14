"""Paths and settings. Everything lives under one project folder."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    home: Path                 # where raw files and the warehouse live
    app_data: Path             # where the Shiny app reads its Parquet files
    timezone: str = "America/New_York"
    tokens: str = "~/.garminconnect"
    request_pause: float = 1.0  # seconds between Garmin requests
    refresh_days: int = 3       # recent days are always re-fetched
    nightsignal_window: int = 90  # nights in the illness-alert baseline (0 = all history)
    demo: bool = False

    @property
    def raw(self) -> Path:
        return self.home / "raw"

    @property
    def warehouse(self) -> Path:
        return self.home / "warehouse.duckdb"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load(demo: bool = False) -> Settings:
    cfg: dict = {}
    path = PROJECT / "config.toml"
    if path.exists():
        cfg = tomllib.loads(path.read_text())
    home = Path(os.environ.get("GARMINLAB_HOME") or cfg.get("data_dir") or PROJECT / "data")
    home = home.expanduser()
    if demo:
        home = PROJECT / "demo"
    return Settings(
        home=home,
        app_data=PROJECT / "app" / "data",
        timezone=cfg.get("timezone", "America/New_York"),
        tokens=cfg.get("tokens", "~/.garminconnect"),
        request_pause=float(cfg.get("request_pause", 1.0)),
        refresh_days=int(cfg.get("refresh_days", 3)),
        nightsignal_window=int(cfg.get("nightsignal_window", 90)),
        demo=demo,
    )
