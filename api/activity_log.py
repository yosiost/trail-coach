"""A small record of each done activity, kept so that a failed Garmin or Strava
fetch never reads as "not done".

One row in config_blobs per source. Only the fields below are kept: no names,
laps or streams.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from api import activity_types
from api.athlete_time import athlete_today, get_athlete_timezone_name
from api.db import get_config_blob, insert_config_blob, replace_config_blob

KEEP_DAYS = 400
_WRITE_TRIES = 5


def _key(source: str) -> str:
    return f"activity_records:{source}"


def _parse(value: str | None) -> dict:
    try:
        records = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return records if isinstance(records, dict) else {}


def _record(source: str, activity: dict, plan: list[dict], seen_at: str) -> dict:
    matched = any(row["date"] == activity["date"]
                  and activity_types.matches_session(activity.get("type", ""), row["session"])
                  for row in plan)
    return {
        "id": activity.get("id"), "source": source, "date": activity["date"],
        "sport": activity.get("type", ""), "distance_km": activity.get("distance_km"),
        "duration_min": activity.get("duration_min"), "elev_gain_m": activity.get("elev_gain_m"),
        "avg_hr": activity.get("avg_hr"), "plan_date": activity["date"] if matched else None,
        "seen_at": seen_at,
    }


def save(source: str, start: date, end: date, activities: list[dict], plan: list[dict]) -> None:
    """Make the records dated start..end match a successful fetch of that range."""
    seen_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lo, hi = start.isoformat(), end.isoformat()
    oldest = (athlete_today() - timedelta(days=KEEP_DAYS)).isoformat()
    fresh = {}
    for a in activities:
        ident = a.get("id") or f"{a['date']}:{a.get('type')}:{a.get('duration_min')}"
        fresh[str(ident)] = _record(source, a, plan, seen_at)
    for _ in range(_WRITE_TRIES):  # another worker may write at the same time
        old = get_config_blob(_key(source))
        kept = {k: r for k, r in _parse(old).items()
                if not lo <= r["date"] <= hi and r["date"] >= oldest}
        new = json.dumps({**kept, **fresh})
        if (insert_config_blob(_key(source), new) if old is None
                else replace_config_blob(_key(source), old, new)):
            return
    logging.warning("activity records not saved: %s kept changing", _key(source))


def _as_of(seen_at: str) -> str:
    """"13:42" for today, else "Dec 28, 13:42", in the athlete's timezone."""
    local = datetime.fromisoformat(seen_at).astimezone(ZoneInfo(get_athlete_timezone_name()))
    clock = local.strftime("%H:%M")
    return clock if local.date() == athlete_today() else f"{local:%b} {local.day}, {clock}"


def last_known(source: str, start: date, end: date) -> tuple[list[dict] | None, str | None]:
    """(saved activities dated start..end, when they were last fetched), in the
    shape a fetch returns. (None, None) without any: unknown, not "no activity"."""
    from api.strava import hr_zone  # strava imports this module
    lo, hi = start.isoformat(), end.isoformat()
    records = [r for r in _parse(get_config_blob(_key(source))).values() if lo <= r["date"] <= hi]
    if not records:
        return None, None
    activities = [{
        "id": r["id"], "date": r["date"], "name": "", "type": r["sport"],
        "distance_km": r["distance_km"], "duration_min": r["duration_min"],
        "elev_gain_m": r["elev_gain_m"], "avg_hr": r["avg_hr"],
        "zone": hr_zone(r["avg_hr"]) if r["avg_hr"] else None,
    } for r in sorted(records, key=lambda r: (r["date"], str(r["id"])))]
    return activities, _as_of(max(r["seen_at"] for r in records))
