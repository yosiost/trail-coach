"""The Today tab's sessions, yesterday's runs and week totals.

Read-only. A number that can't be known (no activity source, failed fetch, plan
without durations) is None, never 0.
"""
from __future__ import annotations

from datetime import date, timedelta

from api import activity_types
from api.strava import read_plan

AVERAGE_WEEKS = 4


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_run(activity: dict) -> bool:
    return activity_types.category(activity.get("type", "")) == activity_types.RUN


def day_plan(day: date, week_start: date) -> dict:
    """The planned session(s) on `day`. `week_start` is the start of this week;
    `day` may fall in the next one. No rows all week means no plan, not rest."""
    start = week_start + timedelta(days=7 * ((day - week_start).days // 7))
    week = read_plan(start, start + timedelta(days=6))
    rows = [r for r in week if r["date"] == day.isoformat()]
    sessions = [
        {"session": r["session"], "km": _num(r["km"]) or None, "vert": _num(r["vert"]) or None,
         "duration_min": _num(r["duration"]) or None, "zone": r["zone"], "notes": r["notes"]}
        for r in rows
        if not activity_types.is_rest_session(r["session"], r["km"], r["duration"])
    ]
    return {"date": day.isoformat(), "has_plan": bool(week), "sessions": sessions}


def run_done(plan: dict, activities: list[dict]) -> bool:
    """Today's run is done: any run today, or a planned hike was hiked."""
    for a in activities:
        if a.get("date") != plan["date"]:
            continue
        if _is_run(a):
            return True
        if (activity_types.category(a.get("type", "")) == activity_types.HIKE
                and any(activity_types.matches_session(a["type"], s["session"]) for s in plan["sessions"])):
            return True
    return False


def yesterday_runs(today: date, activities: list[dict]) -> list[dict]:
    day = (today - timedelta(days=1)).isoformat()
    return [
        {"name": a.get("name") or activity_types.label(a.get("type", "")),
         "distance_km": a.get("distance_km"), "duration_min": a.get("duration_min"),
         "elev_gain_m": a.get("elev_gain_m")}
        for a in activities if a.get("date") == day and _is_run(a)
    ]


def _totals(activities: list[dict], start: date, end: date) -> dict:
    """On-foot time, km and climbing in [start, end] — what This Week counts."""
    acts = [a for a in activities
            if start.isoformat() <= a.get("date", "") <= end.isoformat()
            and activity_types.counts_toward_distance(a.get("type", ""))]
    return {
        "time_min": sum(a.get("duration_min") or 0 for a in acts),
        "km": sum(a.get("distance_km") or 0 for a in acts),
        "vert_m": sum(a.get("elev_gain_m") or 0 for a in acts),
    }


def _has_planned_time(row: dict) -> bool:
    """Whether the session belongs in planned run time: anything with distance,
    plus runs and hikes without it (an incline hike is often 0 km). Bike and
    cross sessions don't, as "done" doesn't count rides."""
    if activity_types.is_rest_session(row["session"], row["km"], row["duration"]):
        return False
    if (_num(row["km"]) or 0) > 0:
        return True
    cats = activity_types.session_categories(row["session"])
    return activity_types.RUN in cats and not cats & {activity_types.BIKE, activity_types.CROSS}


def _planned(rows: list[dict]) -> dict:
    if not rows:
        return {"time_min": None, "km": None, "vert_m": None}
    on_foot = [r for r in rows if _has_planned_time(r)]
    durations = [_num(r["duration"]) for r in on_foot]
    return {
        "time_min": None if any(not d for d in durations) else sum(durations),
        "km": sum(_num(r["km"]) or 0 for r in rows),
        "vert_m": sum(_num(r["vert"]) or 0 for r in rows),
    }


def week_totals(week_start: date, current: list[dict] | None, history: list[dict] | None) -> dict:
    """`current`/`history` are None when those activities are unknown."""
    end = week_start + timedelta(days=6)
    planned = _planned(read_plan(week_start, end))
    done = None if current is None else _totals(current, week_start, end)
    avg = None
    if history is not None:
        prior = _totals(history, week_start - timedelta(weeks=AVERAGE_WEEKS),
                        week_start - timedelta(days=1))
        avg = {k: v / AVERAGE_WEEKS for k, v in prior.items()}

    def cell(block, key):
        value = None if block is None else block[key]
        return None if value is None else round(value, 1)

    return {
        "start": week_start.isoformat(),
        "end": end.isoformat(),
        "totals": {k: {"done": cell(done, k), "planned": cell(planned, k), "avg_4w": cell(avg, k)}
                   for k in ("time_min", "km", "vert_m")},
    }
