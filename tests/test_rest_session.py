"""Rest days: named "Rest", or nothing to do and no sport or workout named."""
from datetime import date

import pytest

from api import activity_types as at, db, garmin, strava, today

_PLAN = ("Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone\n"
         'W1,2026-03-02,Mon,Base,"Intervals 6x800m, 90s rest",8,100,50,Z4\n'
         "W1,2026-03-03,Tue,Base,Rest,0,0,0,\n"
         "W1,2026-03-04,Wed,Base,Yoga + mobility,0,0,,\n"
         "W1,2026-03-05,Thu,Base,Incline hike,0,400,75,Z2\n"
         "W1,2026-03-06,Fri,Base,Off,0,0,,\n")
_INTERVALS, _REST, _YOGA, _HIKE, _OFF = (f"2026-03-0{d}" for d in range(2, 7))


@pytest.mark.parametrize("name,km,duration,rest", [
    ("Intervals 6x800m, 90s rest", "8", "50", False),
    ("Intervals 6x800m, 90s rest", "0", "", False),
    ("Forest run", "10", "60", False),
    ("Forest run", "", "", False),
    ("Rest", "0", "0", True),
    ("Rest day", "", "", True),
    ("rest / mobility", "0", "", True),
    ("REST", "5", "30", True),
    ("Restorative yoga", "0", "", False),
    ("Incline hike", "0", "75", False),
    ("Yoga", "0", "", False),
    ("Strength", "0.0", None, False),
    ("Cross-training", 0, 0, False),
    ("Hill repeats", "", "", False),
    ("Workout", "", "", False),
    ("Off", "0", "", True),
    ("Full rest day", "", "", True),
    ("Off", "0", "30", False),
])
def test_is_rest_session(name, km, duration, rest):
    assert at.is_rest_session(name, km, duration) is rest


def _load():
    db.create_goal("R", "2026-12-31", 20, 600, 7200, 7000, 8000)
    db.set_race_config_blob("plan_csv", _PLAN)


def test_this_week_statuses():
    _load()
    week = strava.get_this_week(week_start=date(2026, 3, 2), injected_activities=[])
    status = {r["date"]: r["status"] for r in week["rows"]}
    assert status[_REST] == status[_OFF] == "rest"
    assert all(status[d] != "rest" for d in (_INTERVALS, _YOGA, _HIKE))


def test_today_sessions_and_planned_time():
    _load()
    start = date(2026, 3, 2)
    assert today.day_plan(date(2026, 3, 2), start)["sessions"][0]["duration_min"] == 50
    assert today.day_plan(date(2026, 3, 6), start)["sessions"] == []
    # intervals 50 + hike 75; "Off" doesn't make the total unknown
    assert today.week_totals(start, [], [])["totals"]["time_min"]["planned"] == 125


def test_legacy_garmin_week(tmp_path, monkeypatch):
    plan = tmp_path / "plan.csv"
    plan.write_text(_PLAN)
    monkeypatch.setattr(garmin, "PLAN_CSV", plan)
    monkeypatch.setattr(garmin, "week_bounds",
                        lambda next_week=False: (date(2026, 3, 2), date(2026, 3, 8)))
    status = {r["date"]: r["status"]
              for r in garmin.get_this_week(injected_activities=[])["rows"]}
    assert status[_REST] == status[_OFF] == "rest"
    assert all(status[d] != "rest" for d in (_INTERVALS, _YOGA, _HIKE))
