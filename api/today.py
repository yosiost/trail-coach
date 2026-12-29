"""The Today tab's sessions, yesterday's runs and week totals.

Read-only. A number that can't be known (no activity source, failed fetch, plan
without durations) is None, never 0.
"""
from __future__ import annotations

from datetime import date, timedelta

from api import activity_types
from api.strava import read_plan

AVERAGE_WEEKS = 4
LOOKAHEAD_DAYS = 14
_METRIC_NAMES = {"sleep_duration": "sleep duration", "sleep_score": "sleep score",
                 "hrv_rmssd": "HRV", "resting_hr": "resting HR"}
# How a worse-than-normal metric reads: (over several days, last night alone).
_WORSE_WORDS = {"sleep_duration": ("below", "short"), "sleep_score": ("below", "low"),
                "hrv_rmssd": ("below", "low"), "resting_hr": ("above", "high")}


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


def _listed(items: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(items[:-1]), items[-1]]))


def _trend_reason(names: list[str]) -> str:
    """"Your HRV has been below your normal and resting HR above your normal ..."."""
    by_side: dict[str, list[str]] = {}
    for name in names:
        by_side.setdefault(_WORSE_WORDS[name][0], []).append(name)
    parts = []
    for side, group in by_side.items():
        listed = _listed([_METRIC_NAMES[n] for n in group])
        verb = "" if parts else ("has been " if len(group) == 1 else "have been ")
        parts.append(f"{listed} {verb}{side} your normal")
    return f"Your {' and '.join(parts)} for several days."


def _night_note(names: list[str]) -> str:
    parts = [f"{_METRIC_NAMES[n]} was {_WORSE_WORDS[n][1]}" for n in names]
    return f"Last night's {_listed(parts)}. One night isn't a trend."


def _average_note(names: list[str]) -> str:
    average = "average" if len(names) == 1 else "averages"
    listed = _listed([_METRIC_NAMES[n] for n in names])
    return f"One unusual night moved your 7-night {listed} {average}. It isn't a trend."


def verdict(metrics: dict, plan: dict) -> dict:
    """The Today headline, and one reason, from fixed rules (no model
    call). A rest day wins, then the worst multi-night trend; a metric with no
    trend yet counts last night. A bad night on a normal trend only changes the
    reason: last night's, else a 7-night average that one earlier night moved.
    Better than normal counts as normal."""
    def answer(headline, reason):
        return {"headline": headline, "reason": reason}

    if plan["has_plan"] and not plan["sessions"]:
        return answer("Rest day.", "Your plan has no session today.")
    rated = {name: m["trend_rating"] or m["night_rating"] for name, m in metrics.items()
             if m["trend_rating"] or m["night_rating"]}
    for level, headline, words in (("off", "Rest or go very easy.", "off"),
                                   ("watch", "Take it easy.", "worth watching")):
        names = [name for name, r in rated.items() if r == level]
        if not names:
            continue
        trend = [n for n in names if metrics[n]["trend_rating"]]
        night = [_METRIC_NAMES[n] for n in names if not metrics[n]["trend_rating"]]
        reasons = [_trend_reason(trend)] if trend else []
        if night:
            verb = "is" if len(night) == 1 else "are"
            reasons.append(f"Your {_listed(night)} {verb} {words}.")
        return answer(headline, " ".join(reasons))
    if not rated:
        return answer("No recovery read.", "There is no recovery rating for today yet.")
    bad_night = [n for n, m in metrics.items() if m["night_rating"] in ("watch", "off")]
    if bad_night:
        return answer("Good to go.", _night_note(bad_night))
    moved = [n for n, m in metrics.items() if m["average_rating"] in ("watch", "off")]
    if moved:
        return answer("Good to go.", _average_note(moved))
    return answer("Good to go.", "Nothing in your recovery is worse than normal.")


def with_status(plan: dict, activities: list[dict] | None, past: bool = False,
                failed: bool = False) -> dict:
    """Mark each session done (an activity of its sport that day) or, on a past
    day, missed. Unknown activities (None) give neither. After a `failed` fetch
    `activities` are the saved ones, and a session without one is unchecked."""
    sessions = []
    for s in plan["sessions"]:
        status = None
        if any(a.get("date") == plan["date"]
               and activity_types.matches_session(a.get("type", ""), s["session"])
               for a in activities or []):
            status = "done"
        elif failed:
            status = "unchecked"
        elif activities is not None and past:
            status = "missed"
        sessions.append({**s, "status": status})
    return {**plan, "sessions": sessions}


def next_session(today_plan: dict, run_is_done: bool, week_start: date) -> dict | None:
    """The first session still to do: today's unless today's run is done, else
    the first planned one in the next LOOKAHEAD_DAYS. `today_plan` has statuses."""
    if not run_is_done:
        for s in today_plan["sessions"]:
            if s["status"] != "done":
                return {"date": today_plan["date"], "session": s}
    today = date.fromisoformat(today_plan["date"])
    for ahead in range(1, LOOKAHEAD_DAYS + 1):
        plan = day_plan(today + timedelta(days=ahead), week_start)
        if plan["sessions"]:
            return {"date": plan["date"], "session": plan["sessions"][0]}
    return None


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
