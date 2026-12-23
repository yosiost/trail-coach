"""Single source of truth for the athlete's local date and timezone.

All athlete-facing "today" decisions use athlete_today() (not date.today()),
so the date rolls over at the athlete's midnight, not the server's UTC midnight.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from api.db import get_config_blob

DEFAULT_ATHLETE_TZ = "Asia/Jerusalem"


def get_athlete_timezone_name() -> str:
    """Configured athlete timezone (IANA name). Falls back to Asia/Jerusalem."""
    name = (get_config_blob("athlete_timezone")
            or os.environ.get("ATHLETE_TIMEZONE", "")
            or DEFAULT_ATHLETE_TZ).strip()
    try:
        ZoneInfo(name)
        return name
    except Exception:
        return DEFAULT_ATHLETE_TZ


def athlete_today() -> date:
    """Today's date in the athlete's configured timezone."""
    tz_name = get_athlete_timezone_name()
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_ATHLETE_TZ)
    return datetime.now(tz).date()
