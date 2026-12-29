"""#85: a failed Garmin or Strava fetch never turns a done session into not done."""
from datetime import date, timedelta

import pytest

from api import activity_log, checkins, db, garmin_errors, garmin_personal, strava

WEEK = date(2026, 12, 20)
TODAY = date(2026, 12, 24)
PLAN = """Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone,RPE,Notes
W1,2026-12-23,Wed,Base,Easy run,8,0,50,Z2,3,
W1,2026-12-24,Thu,Base,Threshold intervals,10,100,60,Z4,7,
W1,2026-12-25,Fri,Base,Hill repeats,8,300,50,Z3,6,
"""


def _act(day, ident="1", kind="running"):
    return {"id": ident, "date": day.isoformat(), "name": "Morning", "type": kind,
            "distance_km": 10.0, "duration_min": 58.0, "elev_gain_m": 110, "avg_hr": 150, "zone": "Z3"}


@pytest.fixture
def app(monkeypatch):
    """(client, the Garmin fetch's result to set, the server module)."""
    import server
    result = {"activities": [], "error": None}

    def fetch(start, end):
        if result["error"]:
            return [], result["error"]
        return [a for a in result["activities"]
                if start.isoformat() <= a["date"] <= end.isoformat()], None

    monkeypatch.setattr(garmin_personal, "garmin_personal_configured", lambda: True)
    monkeypatch.setattr(garmin_personal, "fetch_activities", fetch)
    monkeypatch.setattr(server.wellness, "sync", lambda *a: None)
    monkeypatch.setattr(server, "_activity_cache", {})
    monkeypatch.setattr(server, "_range_cache", {})
    monkeypatch.setattr(server, "_save_cache", lambda data: None)
    for module in (server, strava, activity_log, checkins):
        monkeypatch.setattr(module, "athlete_today", lambda: TODAY)
    monkeypatch.setattr(server, "week_bounds", lambda nxt=False: (WEEK, WEEK + timedelta(days=6)))
    db.create_goal("Race", "2027-03-01", 50, 2000, 1, 2, 3)
    db.set_race_config_blob("plan_csv", PLAN)
    server.app.config.update(TESTING=True)
    client = server.app.test_client()
    client.post("/login", data={"password": "testpw"})
    return client, result, server


def _restart(server):
    server._activity_cache.clear()
    server._range_cache.clear()


def _today(client):
    return client.get("/api/today?force=1").get_json()


def _week(client):
    return client.get(f"/api/week?start={WEEK.isoformat()}").get_json()


def _records():
    import json
    return json.loads(db.get_config_blob("activity_records:garmin") or "{}")


def test_a_successful_fetch_saves_only_the_small_record(app):
    client, result, _ = app
    result["activities"] = [_act(TODAY), _act(TODAY, "2", "yoga")]
    _today(client)
    record = _records()["1"]
    assert set(record) == {"id", "source", "date", "sport", "distance_km", "duration_min",
                           "elev_gain_m", "avg_hr", "plan_date", "seen_at"}
    assert record["source"] == "garmin" and record["plan_date"] == TODAY.isoformat()
    assert _records()["2"]["plan_date"] is None  # yoga doesn't match the run


def test_a_deleted_activity_loses_its_record(app):
    client, result, _ = app
    result["activities"] = [_act(TODAY), _act(TODAY - timedelta(days=1), "2")]
    _today(client)
    result["activities"] = [_act(TODAY - timedelta(days=1), "2")]
    _today(client)
    assert set(_records()) == {"2"}


@pytest.mark.parametrize("restarted", [False, True])
def test_failed_fetch_keeps_done_and_next(app, restarted):
    client, result, server = app
    result["activities"] = [_act(TODAY), _act(TODAY - timedelta(days=1), "2")]
    before, week_before = _today(client), _week(client)
    result["error"] = garmin_errors.UNAVAILABLE
    if restarted:
        _restart(server)
    after, week_after = _today(client), _week(client)
    assert after["next"] == before["next"] and after["next"]["date"] == "2026-12-25"
    assert after["plan"]["run_done"] is True
    assert after["plan"]["today"]["sessions"][0]["status"] == "done"
    assert after["plan"]["yesterday"] == before["plan"]["yesterday"]
    assert [r["distance_km"] for r in after["yesterday"]] == [10.0]
    assert after["week"]["totals"]["km"]["done"] == before["week"]["totals"]["km"]["done"] == 20.0
    assert [r["status"] for r in week_after["rows"]] == [r["status"] for r in week_before["rows"]]
    assert week_after["totals"]["done"] == week_before["totals"]["done"]
    assert after["activity_as_of"] and week_after["activities_as_of"]
    assert after["activity_error"] == week_after["garmin_error"] == garmin_errors.UNAVAILABLE


def test_failed_fetch_without_records_is_unknown_not_missed(app):
    client, result, _ = app
    result["error"] = garmin_errors.UNAVAILABLE
    data, week = _today(client), _week(client)
    assert data["next"]["date"] == TODAY.isoformat()
    assert data["next"]["session"]["status"] == "unchecked"
    assert data["plan"]["yesterday"]["sessions"][0]["status"] == "unchecked"
    assert data["yesterday"] is None and data["activity_as_of"] is None
    assert data["week"]["totals"]["km"]["done"] is None
    assert [(r["status"], r["unchecked"]) for r in week["rows"]] == [
        ("unknown", True), ("today", True), ("future", False)]
    assert week["totals"]["done"] is None and week["activities_as_of"] is None


def test_successful_fetch_with_nothing_is_not_unchecked(app):
    client, _, _ = app
    data, week = _today(client), _week(client)
    assert data["next"]["date"] == TODAY.isoformat()
    assert data["plan"]["today"]["sessions"][0]["status"] is None
    assert data["plan"]["yesterday"]["sessions"][0]["status"] == "missed"
    assert not any(r["unchecked"] for r in week["rows"])


def test_a_day_without_a_record_stays_unchecked_beside_saved_ones(app):
    client, result, server = app
    result["activities"] = [_act(TODAY)]
    _today(client)
    result["error"] = garmin_errors.UNAVAILABLE
    _restart(server)
    week = _week(client)
    assert [r["status"] for r in week["rows"]] == ["unknown", "done", "future"]


def test_check_in_rules_read_the_records_during_a_failure(app):
    client, result, server = app
    result["activities"] = [_act(TODAY)]
    _today(client)
    result["error"] = garmin_errors.UNAVAILABLE
    _restart(server)
    current, previous, failed = server._checkin_activities()
    assert [a["id"] for a in current] == ["1"] and previous is None and failed
    # Laps can't be fetched: nothing new is offered, so there is no Retry that can't work.
    assert checkins.due(current, previous, failed) is None
    assert client.post("/api/checkin", json={"action": "auto"}).get_json()["checkin"] is None


def test_a_stored_check_in_is_shown_and_rewritten_during_a_failure(app, monkeypatch):
    client, result, server = app
    result["activities"] = [_act(TODAY)]
    _today(client)
    key = checkins._key("session", TODAY.isoformat())
    checkins._save(key, {"kind": "session", "date": TODAY.isoformat(), "made_on": TODAY.isoformat(),
                         "text": "Old text.", "context": "stored input", "failed": False})
    result["error"] = garmin_errors.UNAVAILABLE
    _restart(server)
    shown = client.get("/api/checkin").get_json()["checkin"]
    assert shown["state"] == "ready" and shown["text"] == "Old text."
    used = []
    monkeypatch.setattr(checkins, "_call", lambda kind, data, attempt: used.append(data) or "New text.")
    again = client.post("/api/checkin", json={"action": "generate"}).get_json()["checkin"]
    assert used == ["stored input"]
    assert again["text"] == "New text." and again["notice"] is None


def test_chat_week_tool_says_the_activities_are_saved_ones(app):
    from api import chat
    client, result, server = app
    result["activities"] = [_act(TODAY)]
    _today(client)
    result["error"] = garmin_errors.UNAVAILABLE
    _restart(server)
    text = chat._handle_get_week_data(WEEK.isoformat())
    assert "these are the ones saved at" in text
    assert "[DONE] Threshold intervals" in text and "[NOT CHECKED] Easy run" in text


def test_chat_context_says_the_activities_are_saved_ones(app):
    client, result, server = app
    result["activities"] = [_act(TODAY)]
    _today(client)
    result["error"] = garmin_errors.UNAVAILABLE
    _restart(server)
    context = server.build_context()
    assert "these are the ones saved at" in context and "[DONE] Threshold intervals" in context


def test_a_time_from_another_day_carries_its_date(monkeypatch):
    monkeypatch.setattr(activity_log, "athlete_today", lambda: TODAY)
    monkeypatch.setattr(activity_log, "get_athlete_timezone_name", lambda: "Asia/Jerusalem")
    assert activity_log._as_of("2026-12-24T11:42:00+00:00") == "13:42"
    assert activity_log._as_of("2026-12-23T11:42:00+00:00") == "Dec 23, 13:42"


def test_strava_fetches_are_recorded_and_failures_are_not(monkeypatch):
    monkeypatch.setattr(strava, "activity_source", lambda: "strava")
    monkeypatch.setattr(strava, "_fetch_strava_activities", lambda s, e: ([_act(TODAY)], None))
    strava.fetch_activities(WEEK, TODAY)
    monkeypatch.setattr(strava, "_fetch_strava_activities", lambda s, e: ([], "boom"))
    strava.fetch_activities(WEEK, TODAY)
    saved, as_of = activity_log.last_known("strava", WEEK, TODAY)
    assert [a["id"] for a in saved] == ["1"] and as_of
    assert activity_log.last_known("garmin", WEEK, TODAY) == (None, None)
