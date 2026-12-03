"""A planned session is completed only by an activity of its sport; other
activities still show, marked as extras."""
from datetime import date
from api import activity_types as at, db, strava

_PLAN = ("Week,Date,Day,Phase,Session,Distance_km,Vert_m,HR_Zone\n"
         "W1,2026-03-02,Mon,Base,Easy run,8,200,Z2\n"
         "W1,2026-03-03,Tue,Base,Rest,0,0,\n"
         "W1,2026-03-04,Wed,Base,Yoga + mobility,0,0,\n"
         "W1,2026-03-05,Thu,Base,Hills,10,400,Z3\n"
         "W1,2026-03-06,Fri,Base,Cross-training,0,0,Z2\n")


def _act(d, t, km=0.0, vert=0, i=1):
    return {"id": str(i), "date": d, "type": t, "distance_km": km, "elev_gain_m": vert,
            "duration_min": 45, "avg_hr": None, "zone": None}


def _week(acts):
    db.create_goal("R", "2026-12-31", 20, 600, 7200, 7000, 8000)
    db.set_race_config_blob("plan_csv", _PLAN)
    w = strava.get_this_week(week_start=date(2026, 3, 2), injected_activities=acts)
    return {r["date"]: r for r in w["rows"]}, w["summary"]


def test_categories_cover_garmin_and_strava_names():
    assert at.category("trail_running") == at.RUN
    assert at.category("yoga") == at.MOBILITY
    assert at.category("indoor_cycling") == at.BIKE
    assert at.category("walking") == at.HIKE
    assert at.category("mountainbikeride") == at.BIKE   # unmapped Strava name, lowercased


def test_session_keywords():
    assert at.session_categories("Easy") == {at.RUN}       # no sport word -> run
    assert at.session_categories("Easy run + strides") == {at.RUN}  # 'strides' isn't a ride
    assert at.MOBILITY in at.session_categories("Yoga + mobility")
    assert at.RUN in at.session_categories("Power hike")   # running a hike is fine
    assert at.BIKE in at.session_categories("Cross-training")


def test_yoga_does_not_complete_a_run_but_still_shows():
    rows, s = _week([_act("2026-03-02", "yoga")])
    mon = rows["2026-03-02"]
    assert mon["status"] == "missed"
    assert [a["label"] for a in mon["actuals"]] == ["Yoga"]
    assert mon["actuals"][0]["counts"] is False


def test_run_completes_run_and_yoga_is_extra_listed_after():
    rows, _ = _week([_act("2026-03-02", "yoga", i=1), _act("2026-03-02", "running", 8, 150, i=2)])
    mon = rows["2026-03-02"]
    assert mon["status"] == "done"
    assert [(a["label"], a["counts"]) for a in mon["actuals"]] == [("Running", True), ("Yoga", False)]
    assert mon["actual"]["type"] == "running"


def test_yoga_completes_yoga_session_and_run_does_not():
    rows, _ = _week([_act("2026-03-04", "yoga")])
    assert rows["2026-03-04"]["status"] == "done"
    rows, _ = _week([_act("2026-03-04", "running", 5)])
    assert rows["2026-03-04"]["status"] == "missed"


def test_any_activity_on_rest_day_is_done():
    rows, _ = _week([_act("2026-03-03", "yoga")])
    assert rows["2026-03-03"]["status"] == "done"
    assert rows["2026-03-03"]["actuals"][0]["counts"] is True
    rows, _ = _week([])
    assert rows["2026-03-03"]["status"] == "rest"


def test_cross_training_accepts_bike_not_run():
    rows, _ = _week([_act("2026-03-06", "indoor_cycling", 30)])
    assert rows["2026-03-06"]["status"] == "done"
    rows, _ = _week([_act("2026-03-06", "running", 5)])
    assert rows["2026-03-06"]["status"] == "missed"


def test_totals_count_on_foot_only():
    _, s = _week([_act("2026-03-02", "running", 8, 150, i=1),
                  _act("2026-03-03", "walking", 3, 20, i=2),
                  _act("2026-03-06", "cycling", 40, 300, i=3)])
    assert (s["done_km"], s["done_vert"]) == (11.0, 170)
