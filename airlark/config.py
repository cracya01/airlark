"""Load settings from a TOML file."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    telegram_token: str
    typesafe_api_key: str
    owner_chat_id: int | None = None
    db_path: str = "airlark.db"
    timezone: str = "Asia/Shanghai"
    # Times of day (HH:MM, in `timezone`) for the routine check.
    check_times: list[str] = field(default_factory=lambda: ["21:00"])
    # How far back each routine check looks, in hours.
    lookback_hours: int = 48
    jev_model: str = "jev-latest"
    # A release is pushed when Jev's yes-probabilities reach this value.
    noul_threshold: float = 0.5
    # Rough per-request size budget for the Jev state, in characters.
    jev_state_char_budget: int = 20000
    # Max releases per Jev request (each release adds ~3 questions; 120 releases ≈ 40k tokens).
    jev_batch_size: int = 60
    # Subscriptions run to the end of the quarter. One made in the last `season_lead_days`
    # of a quarter (early sign-up for next season's shows) counts toward the next quarter.
    season_lead_days: int = 14
    # After the expiry notice, days to wait for "续订" before cancelling automatically.
    renew_grace_days: int = 7
    mikan_base: str = "https://mikanani.me"
    dmhy_rss: str = "https://share.dmhy.org/topics/rss/sort_id/2/rss.xml"
    ani_rss: str = "https://api.ani.rip/ani-download.xml"
    http_proxy: str | None = None


def load(path: str | Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return Config(**raw)
