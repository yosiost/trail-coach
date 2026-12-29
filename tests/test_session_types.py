"""The one-time backfill of session types (#82). The model is always a fake, so
these tests say nothing about how well a real model classifies."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

import server
from api import checkins, db, llm, security, session_types, strava

TODAY = date(2025, 1, 15)
# No Type column, like a plan made before #79. One date in the past.
PLAN = """Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone,RPE,Notes
W1,2025-01-14,Tue,Build,Past intervals,9,100,55,Z4,8,
W1,2025-01-15,Wed,Build,Threshold intervals 3x12 min,10,100,60,Z4,8,
W1,2025-01-16,Thu,Build,Hill repeats 8x60 s,8,400,50,Z2,7,short and steep
W1,2025-01-17,Fri,Build,B2B easy trail,15,400,110,Z1,3,
W1,2025-01-18,Sat,Build,Long trail run,30,1100,220,Z2,5,
W1,2025-01-19,Sun,Build,Core Type 1 + easy road run,8,0,50,Z2,3,
W1,2025-01-20,Mon,Build,Gym A,0,0,45,,,
"""
ANSWER = {"2025-01-15": "quality", "2025-01-16": "quality", "2025-01-17": "easy",
          "2025-01-18": "long", "2025-01-19": "easy", "2025-01-20": "other"}


class Model:
    def __init__(self):
        self.requests, self.reply = [], None

    def __call__(self, messages, tools, max_tokens, **kwargs):
        self.requests.append((messages, kwargs))
        reply = self.reply
        if reply is None:
            reply = json.dumps({"types": [{"date": d, "type": t, "unsure": d == "2025-01-19"}
                                          for d, t in ANSWER.items()]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                               usage=None)


@pytest.fixture
def app(monkeypatch):
    state = SimpleNamespace(today=TODAY, model=Model())
    for module in (session_types, strava, server):
        monkeypatch.setattr(module, "athlete_today", lambda: state.today)
    monkeypatch.setattr(llm, "completion", state.model)
    monkeypatch.setattr(security, "_RATE_PER_MIN", 0)
    monkeypatch.setattr(security, "_RATE_GLOBAL_PER_MIN", 0)
    goal = db.create_goal("Skyline 50K", "2025-05-01", 50, 2500, 20000, 21000, 25000)
    db.set_active_race_id(goal["id"])
    db.set_race_config_blob("plan_csv", PLAN)
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authed"] = True
    state.client = client
    state.pending = lambda: client.get("/api/session-types").get_json()["pending"]
    state.preview = lambda: client.post("/api/session-types/preview")
    state.save = lambda data, days=None: client.post("/api/session-types", json={
        "race_id": data["race_id"], "days": data["days"] if days is None else days})
    return state


def types():
    return {d: f["Type"] for d, f in db.get_plan_overrides().items() if "Type" in f}


def test_pending_counts_from_today_and_never_calls_the_model(app):
    assert app.pending() == 6
    assert app.model.requests == []


def test_preview_is_one_call_and_writes_nothing(app):
    data = app.preview().get_json()

    assert {d["date"]: d["type"] for d in data["days"]} == ANSWER
    assert [d["date"] for d in data["days"] if d["unsure"]] == ["2025-01-19"]
    assert db.get_plan_overrides() == {}
    assert db.get_race_config_blob("plan_csv") == PLAN
    (messages, kwargs), = app.model.requests
    assert kwargs["single_request"] is True
    sent = json.loads(messages[1]["content"])["plan"]
    assert sent[1] == {"date": "2025-01-16", "session": "Hill repeats 8x60 s", "km": "8",
                       "vert": "400", "zone": "Z2", "notes": "short and steep"}
    assert "2025-01-14" not in messages[1]["content"]
    for rule in ("hill repeats", "back-to-back easy days", "core work", "gym"):
        assert rule in messages[0]["content"]


def test_save_writes_overrides_only_with_the_changed_choice(app):
    data = app.preview().get_json()
    data["days"][4]["type"] = "other"  # changed in the preview

    reply = app.save(data).get_json()

    assert reply.pop("written") == [
        {"date": d["date"], "session": d["session"], "type": d["type"]} for d in data["days"]]
    assert reply == {"saved": 6, "pending": 0}
    assert types() == {**ANSWER, "2025-01-19": "other"}
    assert all(set(f) == {"Type"} for f in db.get_plan_overrides().values())
    assert db.get_race_config_blob("plan_csv") == PLAN


def test_save_writes_only_the_rows_shown(app):
    data = app.preview().get_json()
    extra = [{"date": "2025-01-14", "session": "Past intervals", "type": "quality"},
             {"date": "2025-02-01", "session": "Nothing", "type": "easy"}]

    reply = app.save(data, days=data["days"][:2] + extra).get_json()

    assert [w["date"] for w in reply.pop("written")] == ["2025-01-15", "2025-01-16"]
    assert reply == {"saved": 2, "pending": 4}
    assert set(types()) == {"2025-01-15", "2025-01-16"}


def test_save_skips_a_day_that_changed_after_the_preview(app):
    data = app.preview().get_json()
    strava.update_plan_rows([{"date": "2025-01-15", "field": "Session", "value": "Easy jog"}])
    strava.update_plan_rows([{"date": "2025-01-16", "field": "Type", "value": "easy"}])

    assert app.save(data).get_json()["saved"] == 4
    assert types()["2025-01-15"] == ""
    assert types()["2025-01-16"] == "easy"


def test_save_keeps_other_overrides(app):
    strava.update_plan_rows([{"date": "2025-01-18", "field": "Distance_km", "value": "26"}])

    app.save(app.preview().get_json())

    assert db.get_plan_overrides()["2025-01-18"] == {"Distance_km": "26", "Type": "long"}


def test_a_missing_or_invalid_type_is_unsure_and_not_saved(app):
    app.model.reply = ('```json\n{"types":[{"date":"2025-01-15","type":"quality"},'
                       '{"date":"2025-01-16","type":"sprint"}]}\n```')

    data = app.preview().get_json()

    assert [(d["type"], d["unsure"]) for d in data["days"][:3]] == [
        ("quality", False), ("", True), ("", True)]
    reply = app.save(data).get_json()
    assert (reply["saved"], reply["pending"]) == (1, 5)


def test_the_cap_blocks_the_third_call_of_a_day(app):
    app.model.reply = "not json"  # a failed call counts too
    assert app.preview().status_code == 502
    app.model.reply = None
    assert app.preview().status_code == 200

    blocked = app.preview()

    assert blocked.status_code == 429
    assert blocked.get_json()["error"].startswith("Limit reached")
    assert len(app.model.requests) == 2
    app.today = date(2025, 1, 16)
    assert app.preview().status_code == 200


def test_no_call_when_every_session_has_a_type(app):
    app.save(app.preview().get_json())

    assert app.preview().get_json()["days"] == []
    assert len(app.model.requests) == 1


def test_two_sessions_on_a_date_are_one_entry(app):
    db.set_race_config_blob("plan_csv", PLAN + "W1,2025-01-20,Mon,Build,Shakeout,3,0,20,Z1,2,\n")

    data = app.preview().get_json()

    assert app.pending() == 6
    assert data["days"][-1]["session"] == "Gym A + Shakeout"


def test_a_type_the_plan_already_has_stays_the_choice(app):
    db.set_race_config_blob("plan_csv", (
        "Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone,RPE,Notes,Type\n"
        "W1,2025-01-20,Mon,Build,Track session,6,0,40,Z4,8,,quality\n"
        "W1,2025-01-20,Mon,Build,Shakeout,3,0,20,Z1,2,,\n"))

    data = app.preview().get_json()  # the model says "other" for that date

    assert [(d["type"], d["unsure"]) for d in data["days"]] == [("quality", True)]


def test_save_rejects_a_bad_type_and_another_race(app):
    data = app.preview().get_json()

    bad = app.save(data, days=[{**data["days"][0], "type": "sprint"}])
    other = app.save({**data, "race_id": data["race_id"] + 1})

    assert bad.status_code == 400 and other.status_code == 400
    assert db.get_plan_overrides() == {}


def test_check_ins_use_the_saved_type(app):
    week = lambda: strava.read_plan(date(2025, 1, 12), date(2025, 1, 18))
    hills = next(r for r in week() if r["date"] == "2025-01-16")
    assert not checkins.is_quality(hills)  # Z2: the zone fallback misses it

    app.save(app.preview().get_json())

    hills = next(r for r in week() if r["date"] == "2025-01-16")
    assert checkins.is_quality(hills)


@pytest.mark.parametrize("path, method", [
    ("/api/session-types", "get"), ("/api/session-types", "post"),
    ("/api/session-types/preview", "post")])
def test_routes_require_login(path, method):
    reply = getattr(server.app.test_client(), method)(path)
    assert reply.status_code in (401, 302)
