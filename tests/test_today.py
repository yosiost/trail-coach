"""Today tab: wellness parser, bands and ratings, sync, and missing data."""
import io
import json
import urllib.error
from datetime import date, timedelta

import pytest

from api import db, garmin_personal, today as today_view, wellness
from api.strava import get_this_week

TODAY = date(2026, 12, 25)


def _night(day, asleep=27000, score=85):
    # Field names as in real Personal API responses (via ultra-coach); values made up.
    night = {"calendarDate": day, "sleepTimeSeconds": asleep,
             "sleepStartTimestampGMT": 1_790_000_000_000,
             "sleepStartTimestampLocal": 1_790_007_200_000, "awakeSleepSeconds": 900}
    if score is not None:
        night["sleepScores"] = {"overall": {"value": score, "qualifierKey": "GOOD"}}
    return night


def _hrv(day, avg=70, status="BALANCED"):
    return {"calendarDate": day, "weeklyAvg": 68, "lastNightAvg": avg, "status": status}


def _daily(day, resting=45):
    return {"calendarDate": day, "heartRate": {"minValue": 40, "maxValue": 150, "restingValue": resting}}


def _rows(metric, values, last=None, end=TODAY):
    """`values` on the nights before `end`, then `last` on `end`."""
    rows = [{"night": (end - timedelta(days=len(values) - i)).isoformat(),
             "metric": metric, "value": v, "value_text": None} for i, v in enumerate(values)]
    if last is not None:
        rows.append({"night": end.isoformat(), "metric": metric, "value": last, "value_text": None})
    return rows


# ── Parser ──────────────────────────────────────────────────────────────────

def test_parser_one_full_night():
    rows = wellness.parse_personal_api_wellness(
        [_night("2026-10-01")], {"hrvSummaries": [_hrv("2026-10-01")]}, {"data": [_daily("2026-10-01")]})
    got = {r["metric"]: r["value"] if r["value"] is not None else r["value_text"] for r in rows}
    assert got == {"sleep_duration": 27000, "sleep_score": 85, "hrv_rmssd": 70,
                   "hrv_status": "BALANCED", "resting_hr": 45}
    assert {r["night"] for r in rows} == {"2026-10-01"}


def test_parser_missing_or_non_numeric_gives_no_reading():
    rows = wellness.parse_personal_api_wellness(
        [_night("2026-10-01", asleep=0, score=None), _night("2026-10-02", asleep="7h", score=True)],
        {"hrvSummaries": [_hrv("2026-10-01", avg=None, status=None), _hrv("not-a-date")]},
        {"data": [_daily("2026-10-01", resting=None), _daily(None)]})
    assert rows == []


@pytest.mark.parametrize("payloads", [
    (None, None, None),
    ({"error": "x"}, {"hrvSummaries": "x"}, {"data": [None, 3]}),
    ([], [], []),
])
def test_parser_odd_responses(payloads):
    assert wellness.parse_personal_api_wellness(*payloads) == []


# ── Bands and ratings ───────────────────────────────────────────────────────

BASE = [50.0, 54.0] * 11  # mean 52, population SD 2
OLDER = TODAY - timedelta(days=wellness.RECENT_NIGHTS)  # just past the newest baseline night


@pytest.mark.parametrize("value,higher_is_worse,expected", [
    (52, False, "normal"), (50, False, "normal"), (49.4, False, "watch"),
    (48, False, "watch"), (47.9, False, "off"), (70, False, "normal"),
    (54, True, "normal"), (55, True, "watch"), (57, True, "off"), (30, True, "normal"),
])
def test_rating_counts_only_the_worse_side(value, higher_is_worse, expected):
    assert wellness.rating(value, BASE, higher_is_worse) == expected


def test_no_band_or_rating_under_three_weeks():
    assert wellness.normal_band(BASE[:20]) is None
    assert wellness.rating(40, BASE[:20], False) is None
    assert wellness.rating(None, BASE, False) is None


def test_flat_baseline():
    assert wellness.rating(45, [45] * 21, True) == "normal"
    assert wellness.rating(46, [45] * 21, True) == "off"


def test_hrv_band_is_on_the_log_scale():
    band = wellness.normal_band([40.0, 90.0] * 11, log_scale=True)
    assert band == {"mean": 60.0, "low": 40.0, "high": 90.0}  # geometric mean
    assert wellness.normal_band([0.0] * 21, log_scale=True) is None


def _view(metric, recent, older=BASE):
    """`recent` are the nights ending TODAY (None = no reading)."""
    rows = _rows(metric, older, end=OLDER + timedelta(days=1))
    for back, value in enumerate(reversed(recent)):
        if value is not None:
            rows.append({"night": (TODAY - timedelta(days=back)).isoformat(),
                         "metric": metric, "value": value, "value_text": None})
    return wellness.recovery_view(rows, TODAY)["metrics"][metric]


def test_view_excludes_the_recent_week_from_normal():
    m = _view("resting_hr", [80] * 7)
    assert m["normal"]["mean"] == 52 and m["baseline_nights"] == 22
    assert m["value"] == 80 and m["average"] == 80 and m["rating"] == "off"
    assert m["series"][-1] == {"date": TODAY.isoformat(), "value": 80}


def test_baseline_reaches_back_60_nights():
    rows = _rows("resting_hr", [50] * 80, end=TODAY + timedelta(days=1))
    m = wellness.recovery_view(rows, TODAY)["metrics"]["resting_hr"]
    assert m["baseline_nights"] == 53  # nights 8 to 60


def test_sustained_hrv_drop_is_flagged_by_the_seven_night_average():
    values = [65.0, 71.0] * 23 + [61.0] * 14  # 60 nights, the last 14 low
    old_baseline = values[-29:-1]  # the 28 nights before last night
    assert wellness.rating(61.0, old_baseline, False, log_scale=True) == "normal"
    rows = _rows("hrv_rmssd", values, end=TODAY + timedelta(days=1))
    m = wellness.recovery_view(rows, TODAY)["metrics"]["hrv_rmssd"]
    assert m["average"] == 61 and m["average_rating"] == "watch" and m["rating"] == "watch"


def test_rating_is_the_worse_of_last_night_and_the_average():
    assert _view("resting_hr", [52] * 6 + [57])["rating"] == "off"  # last night
    m = _view("resting_hr", [57] * 6 + [52])
    assert m["rating"] == "off" and m["label"] == "normal"  # last night is in the band


def test_average_needs_four_of_the_seven_nights():
    assert _view("resting_hr", [57, 57, 57])["average"] is None
    assert _view("resting_hr", [57, 57, 57, 57])["average"] == 57


# Per metric: older nights, then the band as a tile shows it. None of the raw
# band edges is a whole bpm / ms / score / minute.
SHOWN = {
    "sleep_duration": ([25170.0, 28830.0] * 11, 25200, 28860),  # 6:59.5-8:00.5
    "sleep_score": ([69.6, 80.4] * 11, 70, 80),
    "hrv_rmssd": ([55.4, 66.6] * 11, 55, 67),
    "resting_hr": ([38.4, 41.3] * 11, 38, 41),
}


@pytest.mark.parametrize("metric", SHOWN)
def test_band_edge_as_shown_is_normal(metric):
    older, low, high = SHOWN[metric]
    for edge in (low, high):
        m = _view(metric, [edge] * 7, older)
        assert (m["normal"]["low"], m["normal"]["high"]) == (low, high)
        assert m["label"] == m["night_rating"] == m["average_rating"] == "normal"


@pytest.mark.parametrize("metric,good,bad,word", [
    ("sleep_duration", 32400, 21600, "off"), ("sleep_score", 90, 60, "off"),
    ("hrv_rmssd", 80, 45, "off"), ("resting_hr", 35, 45, "off"),
    ("sleep_score", 81, 69, "watch"), ("resting_hr", 37, 42, "watch"),
])
def test_outside_the_shown_band_says_good_or_bad(metric, good, bad, word):
    older, low, high = SHOWN[metric]
    usual = (low + high) / 2
    m = _view(metric, [usual] * 6 + [good], older)
    assert m["label"] == "good" and m["rating"] == "normal"
    assert _view(metric, [usual] * 6 + [bad], older)["label"] == word


def test_view_never_shows_an_older_night_as_last_night():
    view = wellness.recovery_view(_rows("sleep_score", BASE, end=OLDER), TODAY)
    m = view["metrics"]["sleep_score"]
    assert m["value"] is None and m["rating"] is None and m["series"]
    assert view["metrics"]["hrv_rmssd"]["series"] == []


def test_the_week_still_rates_when_last_night_is_missing():
    m = _view("resting_hr", [57] * 6 + [None])
    assert m["value"] is None and m["rating"] == "off"


@pytest.mark.parametrize("status", ["BALANCED", "LOW", "POOR", "NONE"])
def test_garmin_hrv_status_does_not_set_the_light(status):
    rows = _rows("hrv_rmssd", BASE, end=OLDER + timedelta(days=1)) + [
        {"night": TODAY.isoformat(), "metric": "hrv_rmssd", "value": 52, "value_text": None},
        {"night": TODAY.isoformat(), "metric": "hrv_status", "value": None, "value_text": status}]
    m = wellness.recovery_view(rows, TODAY)["metrics"]["hrv_rmssd"]
    assert m["rating"] == m["label"] == "normal"
    assert "status" not in m


# ── Storage and sync ────────────────────────────────────────────────────────

def _fake_garmin(monkeypatch, calls, forbidden=(), token_status=None):
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "k")

    def http(code):
        return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO())

    def token():
        if token_status:
            raise http(token_status)
        return "t"

    def get(path, params):
        calls.append((path, dict(params)))
        if any(f in path for f in forbidden):
            raise http(403)
        day = TODAY.isoformat()
        if "sleep" in path:
            return [_night(day)]
        if "hrv" in path:
            return {"hrvSummaries": [_hrv(day)]}
        return {"data": [_daily(day)]}

    monkeypatch.setattr(garmin_personal, "_get_access_token", token)
    monkeypatch.setattr(garmin_personal, "_get_json", get)


def _sleep_ranges(calls):
    return [(p["startDate"], p["endDate"]) for path, p in calls if "sleep" in path]


def test_first_sync_backfills_60_nights_then_only_recent(monkeypatch):
    calls = []
    _fake_garmin(monkeypatch, calls)
    wellness.sync(TODAY)
    ranges = _sleep_ranges(calls)
    assert ranges[0][0] == "2026-10-27" and ranges[-1][1] == "2026-12-25"
    assert all((date.fromisoformat(b) - date.fromisoformat(a)).days < 28 for a, b in ranges)

    calls.clear()
    wellness.sync(TODAY, max_age_s=900)
    assert calls == []  # recent enough
    wellness.sync(TODAY)
    assert _sleep_ranges(calls) == [("2026-12-23", "2026-12-25")]
    assert len(db.get_wellness("2026-01-01", "2026-12-31")) == 5  # one per night per metric


def test_an_install_synced_for_28_days_is_backfilled_once(monkeypatch):
    db.set_config_blob("wellness_sync", json.dumps({"at": 0, "through": "2026-12-24"}))
    calls = []
    _fake_garmin(monkeypatch, calls)
    wellness.sync(TODAY)
    assert _sleep_ranges(calls)[0][0] == "2026-10-27"
    calls.clear()
    wellness.sync(TODAY)
    assert _sleep_ranges(calls) == [("2026-12-23", "2026-12-25")]


def test_missing_permission_is_recorded_and_backfill_retried(monkeypatch):
    calls = []
    _fake_garmin(monkeypatch, calls, forbidden=("hrv-service",))
    wellness.sync(TODAY)
    state = wellness.sync_state()
    assert state["missing"] == ["HRV"] and state["error"] is None and state["through"] is None
    assert {r["metric"] for r in db.get_wellness("2026-01-01", "2026-12-31")} == {
        "sleep_duration", "sleep_score", "resting_hr"}
    calls.clear()
    wellness.sync(TODAY)
    assert _sleep_ranges(calls)[0][0] == "2026-10-27"


def test_refused_key_is_not_reported_as_a_missing_permission(monkeypatch):
    calls = []
    _fake_garmin(monkeypatch, calls, token_status=403)
    wellness.sync(TODAY)
    state = wellness.sync_state()
    assert state["missing"] == [] and "key" in state["error"] and calls == []


def test_real_sync_removes_demo_nights(monkeypatch):
    wellness.seed_demo(TODAY)
    _fake_garmin(monkeypatch, [])
    wellness.sync(TODAY)
    assert {r["source"] for r in db.get_wellness("2026-01-01", "2026-12-31")} == {"garmin"}


# ── Sessions, yesterday, week ───────────────────────────────────────────────

# Sunday-start week of 2026-12-20; TODAY is the Friday.
WEEK = date(2026, 12, 20)
PLAN = """Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone,RPE,Notes
W1,2026-12-21,Mon,Base,Easy run,8,200,50,Z2,3,
W1,2026-12-25,Fri,Base,Hill repeats,7,350,55,Z4,7,
W1,2026-12-26,Sat,Base,Rest,0,0,0,,,
W2,2026-12-27,Sun,Base,Long run,20,600,150,Z2,4,
"""


def _act(day, type="running", km=10.0, vert=100, minutes=60.0):
    return {"date": day, "type": type, "name": "A", "distance_km": km,
            "elev_gain_m": vert, "duration_min": minutes}


def _save_plan():
    db.create_goal("Race", "2027-03-01", 50, 2400, 1, 2, 3)
    db.set_race_config_blob("plan_csv", PLAN)


def test_day_plan_rest_session_next_week_and_no_plan():
    _save_plan()
    assert today_view.day_plan(TODAY, WEEK)["sessions"][0]["session"] == "Hill repeats"
    rest = today_view.day_plan(TODAY + timedelta(days=1), WEEK)
    assert rest["has_plan"] and rest["sessions"] == []
    assert today_view.day_plan(TODAY + timedelta(days=2), WEEK)["sessions"][0]["km"] == 20
    assert today_view.day_plan(TODAY + timedelta(days=30), WEEK)["has_plan"] is False


def test_run_done_needs_a_run_today():
    plan = {"date": TODAY.isoformat(), "sessions": [{"session": "Hill repeats"}]}
    assert not today_view.run_done(plan, [_act("2026-12-24"), _act("2026-12-25", "yoga")])
    assert today_view.run_done(plan, [_act("2026-12-25", "trail_running")])


def test_yesterday_lists_runs_only():
    acts = [_act("2026-12-24"), _act("2026-12-24", "cycling"), _act("2026-12-23")]
    assert len(today_view.yesterday_runs(TODAY, acts)) == 1


def test_week_totals_and_four_week_average():
    _save_plan()
    history = [_act("2026-11-22"), _act("2026-12-19"), _act("2026-11-21", km=999)]
    totals = today_view.week_totals(WEEK, [_act("2026-12-21"), _act("2026-12-22", "cycling")], history)["totals"]
    assert totals["km"] == {"done": 10.0, "planned": 15.0, "avg_4w": 5.0}
    assert totals["time_min"] == {"done": 60.0, "planned": 105.0, "avg_4w": 30.0}
    assert totals["vert_m"] == {"done": 100, "planned": 550.0, "avg_4w": 50.0}


def test_unknown_week_numbers_are_none_not_zero():
    totals = today_view.week_totals(WEEK, None, None)["totals"]
    assert all(v is None for row in totals.values() for v in row.values())


def test_planned_time_includes_a_hike_without_distance():
    db.create_goal("Race", "2027-03-01", 50, 2400, 1, 2, 3)
    db.set_race_config_blob("plan_csv", PLAN.replace(
        "W2,2026-12-27", "W1,2026-12-24,Thu,Base,Incline hike,0,400,75,Z2,4,\n"
        "W1,2026-12-23,Wed,Base,Easy spin,0,0,45,Z1,2,\n"
        "W1,2026-12-22,Tue,Base,Strength,0,0,30,,,\nW2,2026-12-27"))
    totals = today_view.week_totals(WEEK, [], [])["totals"]
    assert totals["time_min"]["planned"] == 180.0  # 50 + 55 + the 75 min hike
    assert totals["vert_m"]["planned"] == 950.0


@pytest.mark.parametrize("field,value", [("Session", "Incline hike"), ("Distance_km", "4")])
def test_overridden_session_has_unknown_duration(field, value):
    _save_plan()
    db.set_plan_overrides([{"date": TODAY.isoformat(), "field": field, "value": value}])
    assert today_view.day_plan(TODAY, WEEK)["sessions"][0]["duration_min"] is None
    assert today_view.week_totals(WEEK, [], [])["totals"]["time_min"]["planned"] is None


def test_other_overrides_keep_the_duration():
    _save_plan()
    db.set_plan_overrides([{"date": TODAY.isoformat(), "field": "Notes", "value": "shade"}])
    assert today_view.day_plan(TODAY, WEEK)["sessions"][0]["duration_min"] == 55


def test_forest_run_is_not_a_rest_day():
    db.create_goal("Race", "2027-03-01", 50, 2400, 1, 2, 3)
    db.set_race_config_blob("plan_csv", PLAN.replace("Hill repeats", "Forest run"))
    assert today_view.day_plan(TODAY, WEEK)["sessions"][0]["session"] == "Forest run"
    row = next(r for r in get_this_week(week_start=WEEK, injected_activities=[])["rows"]
               if r["date"] == TODAY.isoformat())
    assert row["status"] != "rest"


def test_demo_nights_never_replace_real_ones():
    db.upsert_wellness(_rows("resting_hr", [], last=41), "garmin")
    wellness.seed_demo(TODAY)
    night = {r["metric"]: r for r in db.get_wellness(TODAY.isoformat(), TODAY.isoformat())}
    assert night["resting_hr"]["value"] == 41 and night["resting_hr"]["source"] == "garmin"
    assert night["sleep_score"]["source"] == "demo"


def test_hrv_status_without_a_value_gives_no_light():
    rows = [{"night": TODAY.isoformat(), "metric": "hrv_status", "value": None, "value_text": "BALANCED"}]
    m = wellness.recovery_view(rows, TODAY)["metrics"]["hrv_rmssd"]
    assert m["value"] is None and m["rating"] is None and m["label"] is None


SLEEP = [7 * 3600, 8 * 3600] * 11


@pytest.mark.parametrize("metric,older,usual,extreme", [
    ("sleep_duration", SLEEP, 7.5 * 3600, 3 * 3600),
    ("resting_hr", BASE, 52, 70),
    ("hrv_rmssd", [55.0, 65.0] * 11, 60.0, 25.0),
])
@pytest.mark.parametrize("nights_ago", [0, 6])
def test_one_extreme_night_does_not_move_the_trend(metric, older, usual, extreme, nights_ago):
    recent = [usual] * 7
    recent[-1 - nights_ago] = extreme
    m = _view(metric, recent, older)
    assert m["average_rating"] != "normal"  # the average alone would be moved
    assert m["trend_rating"] == "normal"
    got = today_view.verdict({metric: m}, SESSION)
    assert got["headline"] == "Good to go."
    assert ("One night isn't a trend." in got["reason"]) == (nights_ago == 0)


@pytest.mark.parametrize("metric,older,usual,bad", [
    ("sleep_duration", SLEEP, 7.5 * 3600, 3 * 3600),
    ("resting_hr", BASE, 52, 70),
    ("hrv_rmssd", [55.0, 65.0] * 11, 60.0, 25.0),
])
def test_three_bad_nights_move_the_trend(metric, older, usual, bad):
    assert _view(metric, [usual] * 4 + [bad] * 3, older)["trend_rating"] == "off"


@pytest.mark.parametrize("metric,older,usual,bad", [
    ("sleep_duration", SLEEP, 7.5 * 3600, 6 * 3600),
    ("resting_hr", BASE, 52, 58),
    ("hrv_rmssd", [55.0, 65.0] * 11, 60.0, 47.0),
])
def test_three_moderately_bad_nights_change_the_headline(metric, older, usual, bad):
    m = _view(metric, [usual] * 4 + [bad] * 3, older)
    assert m["night_rating"] == "off" and m["average_rating"] == "watch"
    assert today_view.verdict({metric: m}, SESSION)["headline"] == "Take it easy."


# ── Verdict, statuses and the next session ──────────────────────────────────

def _metrics(night=None, trend=True, **ratings):
    """`ratings` are the multi-night trend; `night` overrides last night, which
    otherwise matches it. `trend=False` means too few recent nights for one."""
    names = ("sleep_duration", "sleep_score", "hrv_rmssd", "resting_hr")
    out = {}
    for n in names:
        value = ratings.get(n, "normal")
        out[n] = {"trend_rating": value if trend else None,
                  "average_rating": value if trend else None,
                  "night_rating": (night or {}).get(n, value)}
    return out


SESSION = {"has_plan": True, "sessions": [{"session": "Easy run"}]}


@pytest.mark.parametrize("ratings,headline", [
    ({}, "Good to go."),
    ({"hrv_rmssd": "watch"}, "Take it easy."),
    ({"hrv_rmssd": "watch", "resting_hr": "off"}, "Rest or go very easy."),
    ({"sleep_score": None}, "Good to go."),
])
def test_verdict_follows_the_worst_rating(ratings, headline):
    assert today_view.verdict(_metrics(**ratings), SESSION)["headline"] == headline


def test_verdict_reason_names_the_metrics():
    got = today_view.verdict(_metrics(sleep_score="off", hrv_rmssd="off", resting_hr="off"), SESSION)
    assert got["reason"] == ("Your sleep score and HRV have been below your normal and "
                             "resting HR above your normal for several days.")


def test_trend_off_wins_over_a_normal_night():
    night = {"resting_hr": "normal"}
    got = today_view.verdict(_metrics(night=night, resting_hr="off"), SESSION)
    assert got == {"headline": "Rest or go very easy.",
                   "reason": "Your resting HR has been above your normal for several days."}


@pytest.mark.parametrize("level", ["watch", "off"])
def test_one_bad_night_on_a_normal_trend_is_only_a_note(level):
    got = today_view.verdict(_metrics(night={"hrv_rmssd": level}), SESSION)
    assert got == {"headline": "Good to go.",
                   "reason": "Last night's HRV was low. One night isn't a trend."}


def test_night_note_names_every_bad_metric():
    night = {"sleep_duration": "off", "resting_hr": "watch"}
    assert today_view.verdict(_metrics(night=night), SESSION)["reason"] == (
        "Last night's sleep duration was short and resting HR was high. One night isn't a trend.")


@pytest.mark.parametrize("night,line", [
    ({"resting_hr": "off"}, "Last night's resting HR was high."),
    ({"hrv_rmssd": "watch", "sleep_duration": "off"},
     "Last night's sleep duration was short and HRV was low."),
    ({"hrv_rmssd": "watch", "resting_hr": "off"},
     "Last night's HRV was low and resting HR was high."),
])
def test_bad_last_night_line(night, line):
    got = today_view.verdict(_metrics(night=night), SESSION)
    assert got == {"headline": "Good to go.", "reason": f"{line} One night isn't a trend."}


# The cases confirmed on #81, from made-up nights: (older nights, usual, extreme, good).
NIGHTS = {"hrv_rmssd": ([55.0, 65.0] * 11, 60.0, 25.0, 80.0), "resting_hr": (BASE, 52, 80, 45)}
NOTHING = "Nothing in your recovery is worse than normal."
RHR_MOVED = "One unusual night moved your 7-night resting HR average. It isn't a trend."


def _case(metric, last, earlier="usual"):
    """A metric whose night two days ago was `earlier` and last night `last`."""
    older, usual, extreme, good = NIGHTS[metric]
    values = {"usual": usual, "extreme": extreme, "good": good, "none": None}
    return _view(metric, [usual] * 4 + [values[earlier], usual, values[last]], older)


@pytest.mark.parametrize("cases,labels,line", [
    ({"resting_hr": ("usual",), "hrv_rmssd": ("good",)}, ["normal", "good"], NOTHING),
    ({"resting_hr": ("none", "extreme")}, ["off"], RHR_MOVED),
    ({"resting_hr": ("usual", "extreme")}, ["normal"], RHR_MOVED),
    ({"resting_hr": ("good", "extreme")}, ["good"], RHR_MOVED),
    ({"hrv_rmssd": ("extreme",), "resting_hr": ("none", "extreme")}, ["off", "off"],
     "Last night's HRV was low. One night isn't a trend."),
    ({"resting_hr": ("none",), "hrv_rmssd": ("none",)}, ["normal", "normal"], NOTHING),
    ({"hrv_rmssd": ("usual", "extreme"), "resting_hr": ("none", "extreme")}, ["normal", "off"],
     "One unusual night moved your 7-night HRV and resting HR averages. It isn't a trend."),
])
def test_line_under_good_to_go(cases, labels, line):
    metrics = {name: _case(name, *case) for name, case in cases.items()}
    assert [m["label"] for m in metrics.values()] == labels
    assert today_view.verdict(metrics, SESSION) == {"headline": "Good to go.", "reason": line}


def test_no_night_note_beside_a_bad_trend():
    got = today_view.verdict(_metrics(night={"hrv_rmssd": "off"}, resting_hr="watch"), SESSION)
    assert got["headline"] == "Take it easy." and "Last night" not in got["reason"]


def test_normal_trend_and_night():
    assert today_view.verdict(_metrics(), SESSION) == {
        "headline": "Good to go.", "reason": "Nothing in your recovery is worse than normal."}


def test_without_a_trend_last_night_decides():
    got = today_view.verdict(_metrics(trend=False, resting_hr="watch"), SESSION)
    assert got == {"headline": "Take it easy.", "reason": "Your resting HR is worth watching."}


def test_rest_day_wins_and_no_plan_is_not_a_rest_day():
    off = _metrics(resting_hr="off")
    assert today_view.verdict(off, {"has_plan": True, "sessions": []})["headline"] == "Rest day."
    assert today_view.verdict(off, {"has_plan": False, "sessions": []})["headline"] == "Rest or go very easy."
    night = _metrics(night={"hrv_rmssd": "off"})
    assert today_view.verdict(night, {"has_plan": True, "sessions": []})["reason"] == "Your plan has no session today."


def test_no_ratings_is_not_good_to_go():
    nothing = {n: {"trend_rating": None, "night_rating": None} for n in _metrics()}
    assert today_view.verdict(nothing, SESSION)["headline"] == "No recovery read."


def test_session_status_needs_a_matching_sport():
    plan = {"date": TODAY.isoformat(), "sessions": [{"session": "Hill repeats"}, {"session": "Yoga"}]}
    got = today_view.with_status(plan, [_act(TODAY.isoformat())])
    assert [s["status"] for s in got["sessions"]] == ["done", None]
    got = today_view.with_status(plan, [], past=True)
    assert [s["status"] for s in got["sessions"]] == ["missed", "missed"]
    got = today_view.with_status(plan, None, past=True)
    assert [s["status"] for s in got["sessions"]] == [None, None]


def test_next_session_is_the_first_not_done():
    _save_plan()
    plan = today_view.with_status(today_view.day_plan(TODAY, WEEK), [])
    assert today_view.next_session(plan, False, WEEK)["session"]["session"] == "Hill repeats"
    # Run done: Saturday is rest, so Sunday of the next week.
    got = today_view.next_session(plan, True, WEEK)
    assert got["date"] == "2026-12-27" and got["session"]["session"] == "Long run"
    later = {"date": "2027-02-01", "sessions": []}
    assert today_view.next_session(later, False, WEEK) is None


# ── Endpoint ────────────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    import server
    for var in ("GARMIN_PERSONAL_API_KEY", "STRAVA_CLIENT_ID", "SEED_DEMO_DATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(server, "_activity_cache", {})
    monkeypatch.setattr(server, "_range_cache", {})
    monkeypatch.setattr(server, "_save_cache", lambda data: None)
    monkeypatch.setattr(server, "athlete_today", lambda: TODAY)
    monkeypatch.setattr(server, "week_bounds", lambda nxt=False: (WEEK, WEEK + timedelta(days=6)))
    server.app.config.update(TESTING=True)
    c = server.app.test_client()
    c.post("/login", data={"password": "testpw"})
    return c


def test_today_with_nothing_connected(client):
    data = client.get("/api/today").get_json()
    assert data["wellness"] == {"connected": False, "demo": False, "has_data": False,
                                "missing": [], "error": None}
    assert data["yesterday"] is None and data["activity_source"] == "none"
    assert data["goal"] is None and data["next"] is None
    assert data["verdict"]["headline"] == "No recovery read."
    assert data["week"]["totals"]["km"]["done"] is None


def test_today_demo_mode_has_wellness(client, monkeypatch):
    monkeypatch.setenv("SEED_DEMO_DATA", "1")
    data = client.get("/api/today").get_json()
    assert data["wellness"]["demo"] is True
    assert all(m["value"] is not None and m["rating"] for m in data["recovery"]["metrics"].values())


def test_today_key_without_wellness_permission_is_not_an_error(client, monkeypatch):
    _fake_garmin(monkeypatch, [], forbidden=("sleep-service", "hrv-service", "usersummary"))
    monkeypatch.setattr(garmin_personal, "fetch_activities", lambda s, e: ([], None))
    r = client.get("/api/today")
    assert r.status_code == 200
    assert r.get_json()["wellness"]["missing"] == ["sleep", "HRV", "resting HR"]


def test_today_failed_activity_fetch_is_unknown_not_zero(client, monkeypatch):
    _fake_garmin(monkeypatch, [])
    monkeypatch.setattr(garmin_personal, "fetch_activities", lambda s, e: ([], "Garmin rate limited"))
    data = client.get("/api/today").get_json()
    assert data["activity_error"] == "Garmin rate limited"
    assert data["yesterday"] is None
    assert data["week"]["totals"]["km"] == {"done": None, "planned": None, "avg_4w": None}


def test_today_marks_done_and_missed_and_picks_the_next_session(client, monkeypatch):
    _save_plan()
    db.set_race_config_blob("plan_csv", PLAN.replace(
        "W1,2026-12-25", "W1,2026-12-24,Thu,Base,Tempo run,9,200,50,Z3,6,\nW1,2026-12-25"))
    _fake_garmin(monkeypatch, [])
    monkeypatch.setattr(garmin_personal, "fetch_activities", lambda s, e: ([], None))
    data = client.get("/api/today").get_json()
    assert data["goal"] == {"name": "Race", "date": "2027-03-01"}
    assert [s["status"] for s in data["plan"]["yesterday"]["sessions"]] == ["missed"]
    assert data["next"]["date"] == "2026-12-25" and data["next"]["session"]["session"] == "Hill repeats"

    import server
    server._range_cache.clear()
    server._activity_cache.clear()
    monkeypatch.setattr(garmin_personal, "fetch_activities",
                        lambda s, e: ([_act(TODAY.isoformat())], None))
    data = client.get("/api/today?force=1").get_json()
    assert data["plan"]["run_done"] is True
    assert data["plan"]["today"]["sessions"][0]["status"] == "done"
    assert data["next"]["date"] == "2026-12-27"


def test_chat_context_does_not_read_or_fetch_wellness(client, monkeypatch):
    import server
    calls = []
    _fake_garmin(monkeypatch, calls)
    monkeypatch.setattr(garmin_personal, "fetch_activities", lambda s, e: ([], None))
    wellness.seed_demo(TODAY)
    context = server.build_context()
    assert calls == [] and "HRV" not in context.split("Athlete knowledge base")[0]
