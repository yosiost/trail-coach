"""Coach check-ins (#78): which days get one, made once and stored, and the
caps on model calls. The model is always a fake."""
import json
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import server
from api import athlete_time, chat as chat_mod, checkins, db, garmin_personal, llm, planner, strava

REAL_ACTIVITY_LAPS = chat_mod._activity_laps

# Sunday-start weeks. Today is Thursday of the week of Jan 12.
TODAY = date(2025, 1, 16)
PLAN = """Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone,RPE,Notes,Type
W1,2025-01-07,Tue,Base,Intervals,9,100,55,Z4,8,,quality
W1,2025-01-11,Sat,Base,Long run,24,900,180,Z2,5,,long
W2,2025-01-12,Sun,Build,Easy run,8,100,50,Z2,3,,easy
W2,2025-01-13,Mon,Build,Rest,0,,,,,,other
W2,2025-01-14,Tue,Build,Gym,0,,45,Z3,5,,other
W2,2025-01-15,Wed,Build,Easy run,8,100,50,Z2,3,,easy
W2,2025-01-16,Thu,Build,Hill repeats,10,400,65,Z4,8,6x3min,quality
W2,2025-01-18,Sat,Build,Long run,26,1100,200,Z2,5,,long
"""


def act(day, km=10, kind="running", id=None):
    return {"id": id or int(day.replace("-", "")), "date": day, "name": "Run", "type": kind,
            "distance_km": km, "elev_gain_m": 100, "duration_min": 60, "avg_hr": 150, "zone": "Z3"}


class Model:
    """A fake llm.completion that counts its calls."""

    def __init__(self):
        self.calls, self.fail, self.delay, self.requests = 0, False, 0.0, []

    def __call__(self, messages, tools, max_tokens, **kwargs):
        self.calls += 1
        self.requests.append((messages, kwargs))
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("model down")
        text = f"Check-in number {self.calls}."
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                               usage={"prompt_tokens": 100, "completion_tokens": 20})


@pytest.fixture
def app(monkeypatch):
    state = SimpleNamespace(today=TODAY, activities=[act("2025-01-16")], laps="Lap data: lap 1, lap 2")
    for module in (athlete_time, strava, checkins, server):
        monkeypatch.setattr(module, "athlete_today", lambda: state.today)
    for module in (strava, server):
        monkeypatch.setattr(module, "activity_source", lambda: "strava")
    monkeypatch.setattr(server, "fetch_activities", lambda start, end: (
        [a for a in state.activities if start.isoformat() <= a["date"] <= end.isoformat()], None))
    monkeypatch.setattr(server, "_save_cache", lambda data: None)
    monkeypatch.setattr(chat_mod, "_activity_laps",
                        lambda activity_id: (state.laps, state.laps.startswith("Lap data")))
    state.model = Model()
    monkeypatch.setattr(llm, "completion", state.model)
    server._activity_cache.clear()
    server._range_cache.clear()

    goal = db.create_goal("Skyline 50K", "2025-05-01", 50, 2500, 20000, 21000, 25000)
    db.set_active_race_id(goal["id"])
    db.set_race_config_blob("plan_csv", PLAN)
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authed"] = True
    state.client = client

    def post(action="auto"):
        server._activity_cache.clear()
        server._range_cache.clear()
        return client.post("/api/checkin", json={"action": action}).get_json()["checkin"]

    def get():
        return client.get("/api/checkin").get_json()["checkin"]

    state.post, state.get = post, get
    yield state
    server._activity_cache.clear()
    server._range_cache.clear()


def _weekly_done(app):
    """Store this week's brief on its first day, so session tests see sessions."""
    today, app.today = app.today, date(2025, 1, 12)
    assert app.post()["kind"] == "week"
    app.today = today
    app.model.calls = 0


# ── C24: key sessions and the week, once ─────────────────────────────────────

def _keys(week_start):
    return set(checkins.key_sessions(strava.read_plan(week_start, week_start + timedelta(days=6))))


def test_c24_key_sessions_are_the_quality_session_and_the_long_run(app):
    assert _keys(date(2025, 1, 12)) == {"2025-01-16", "2025-01-18"}


def _row(day, session="Run", km="", duration="", kind=""):
    return {"date": day, "session": session, "km": km, "duration": duration, "zone": "", "type": kind}


@pytest.mark.parametrize("rows,long_day", [
    # Typed long and planned by time: not the easy run that has a distance.
    ([_row("d1", "Easy run", km="8", kind="easy"), _row("d2", "Long run", duration="180", kind="long")], "d2"),
    # The type wins over a bigger distance, and may be a hike.
    ([_row("d1", km="20", kind="easy"), _row("d2", "Long hike", duration="240", kind="long")], "d2"),
    # No types: by time when the week is planned by duration, or partly so.
    ([_row("d1", duration="50"), _row("d2", duration="180")], "d2"),
    ([_row("d1", km="8"), _row("d2", duration="180")], "d2"),
    ([_row("d1", km="30"), _row("d2", duration="60")], "d1"),
])
def test_c24_the_long_run_of_a_week(rows, long_day):
    assert set(checkins.key_sessions(rows)) == {long_day}


@pytest.mark.parametrize("splits,calls", [([], 0), ([{
    "label": "running", "count": 1, "distance_km": 10, "duration_min": 60, "pace_min_km": 6,
    "elev_gain_m": 100, "elev_loss_m": 100, "avg_hr": 150, "zone": "Z3", "max_hr": 170}], 1)])
def test_no_call_for_a_garmin_activity_without_splits(app, monkeypatch, splits, calls):
    _weekly_done(app)
    monkeypatch.setattr(chat_mod, "_activity_laps", REAL_ACTIVITY_LAPS)
    monkeypatch.setattr(chat_mod, "activity_source", lambda: "garmin")
    monkeypatch.setattr(garmin_personal, "fetch_activity_breakdown",
                        lambda activity_id: {"splits": splits, "hr_zone_min": [1, 2, 3, 4, 5]})
    app.post()
    assert app.model.calls == calls


@pytest.mark.parametrize("zone,expected", [
    ("Z3", True), ("Z4", True), ("Z2-Z3", True), ("Z2-4", True), ("Z2", False), ("Z1-Z2", False), ("", False),
])
def test_c24_without_a_type_the_hr_zone_decides(zone, expected):
    row = {"session": "חזרות", "km": "10", "duration": "60", "zone": zone, "type": ""}
    assert checkins.is_quality(row) is expected


def test_c24_a_type_overrules_the_zone_and_gym_is_not_quality():
    assert not checkins.is_quality({"session": "Run", "km": "8", "duration": "", "zone": "Z4", "type": "easy"})
    assert not checkins.is_quality({"session": "Gym", "km": "0", "duration": "45", "zone": "Z3", "type": ""})


@pytest.mark.parametrize("day", ["2025-01-15", "2025-01-14", "2025-01-13"])
def test_c24_easy_gym_and_rest_days_get_none(app, day):
    _weekly_done(app)
    app.today, app.activities = date.fromisoformat(day), [act(day)]
    view = app.post()
    assert view is None or view["kind"] == "week"  # the Sunday brief, the day after
    assert app.model.calls == 0


def test_c24_nothing_before_the_activity_syncs(app):
    _weekly_done(app)
    app.activities = []
    app.post()
    assert app.model.calls == 0
    app.activities = [act("2025-01-16")]
    assert app.post()["state"] == "ready"
    assert app.model.calls == 1


def test_c24_long_run_gets_one(app):
    _weekly_done(app)
    app.today, app.activities = date(2025, 1, 18), [act("2025-01-18", km=26)]
    view = app.post()
    assert (view["kind"], view["date"], view["state"]) == ("session", "2025-01-18", "ready")


def test_c24_made_once_then_read_from_storage(app):
    _weekly_done(app)
    first = app.post()
    for _ in range(3):
        assert app.post()["text"] == first["text"]
        assert app.get()["text"] == first["text"]
    assert app.model.calls == 1


def test_c24_reading_never_calls_the_model(app):
    assert app.get()["state"] == "due"
    assert app.model.calls == 0


def test_c24_refresh_regenerates_on_purpose(app):
    _weekly_done(app)
    first = app.post()
    assert app.post("generate")["text"] != first["text"]
    assert app.model.calls == 2


def test_c24_weekly_brief_once_with_planned_against_done(app):
    app.today = date(2025, 1, 12)
    app.activities = [act("2025-01-07", km=9)]
    assert app.post()["kind"] == "week"
    app.post()
    assert app.model.calls == 1
    data = app.model.requests[0][0][1]["content"]
    assert "Planned: 33 km, 1000 m" in data and "Done: 9 km" in data
    assert "- done: Tuesday Jan 07: Intervals" in data
    assert "- missed: Saturday Jan 11: Long run" in data
    assert "Hill repeats" in data


def test_c24_yesterdays_stays_until_the_next_run(app):
    _weekly_done(app)
    app.post()
    app.today, app.activities = date(2025, 1, 17), [act("2025-01-16")]
    assert app.post()["date"] == "2025-01-16"
    app.activities.append(act("2025-01-17"))
    assert app.post() is None
    assert app.model.calls == 1


def test_no_call_without_lap_data(app):
    _weekly_done(app)
    app.laps = "No lap data returned (activity may not have laps recorded)"
    assert app.post()["state"] == "error"  # not "due", which reads as still writing
    assert app.post("generate")["state"] == "error"
    assert app.model.calls == 0
    db.delete_config_blob(f"checkin:{db.get_active_race_id()}:session:2025-01-16")
    app.laps = "Lap data: lap 1"
    assert app.post()["state"] == "ready"


def test_prompt_has_the_plan_and_laps_but_no_average_heart_rate(app):
    _weekly_done(app)
    app.post()
    messages, kwargs = app.model.requests[-1]
    data = messages[1]["content"]
    assert "Hill repeats" in data and "Lap data: lap 1" in data and "150" not in data
    assert kwargs["single_request"] is True


# ── Settings ─────────────────────────────────────────────────────────────────

def test_off_shows_nothing_and_calls_nothing(app):
    assert app.client.put("/api/checkin/mode", json={"mode": "off"}).status_code == 200
    assert app.post() is None and app.post("generate") is None and app.get() is None
    assert app.model.calls == 0


def test_on_demand_calls_only_on_press(app):
    app.client.put("/api/checkin/mode", json={"mode": "on_demand"})
    assert app.post()["state"] == "offer"
    assert app.model.calls == 0
    assert app.post("generate")["state"] == "ready"
    assert app.model.calls == 1


def test_unknown_mode_is_refused(app):
    assert app.client.put("/api/checkin/mode", json={"mode": "often"}).status_code == 400


def test_usage_is_logged_without_text(app, capsys):
    app.post()
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("checkin_metrics "))
    record = json.loads(line.split(" ", 1)[1])
    assert (record["status"], record["input_tokens"], record["output_tokens"]) == ("ok", 100, 20)
    assert record["total_ms"] >= 0 and "Check-in number" not in line


# ── C25: caps, the retry and the lock ────────────────────────────────────────

def test_c25_twenty_rapid_loads_make_one_call(app):
    _weekly_done(app)
    for _ in range(20):
        app.post()
    assert app.model.calls == 1


def test_c25_loads_at_the_same_moment_make_one_call(app):
    app.model.delay = 0.5
    server._refresh_cache_now()
    views = []

    def load():
        client = server.app.test_client()
        with client.session_transaction() as session:
            session["authed"] = True
        views.append(client.post("/api/checkin", json={"action": "auto"}).get_json()["checkin"])

    threads = [threading.Thread(target=load) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert app.model.calls == 1
    assert {v["state"] for v in views} <= {"ready", "pending"}
    assert any(v["state"] == "ready" for v in views)


def test_c25_a_model_that_always_fails_is_called_twice_then_shows_the_error(app):
    _weekly_done(app)
    app.model.fail = True
    for _ in range(20):
        view = app.post()
    assert app.model.calls == 2
    assert view["state"] == "error"


def test_c25_retry_counts_toward_the_cap(app):
    app.model.fail = True
    app.post()
    view = app.post("generate")
    assert app.model.calls == 2
    assert view["notice"] == checkins.LIMIT_DAY


def test_c25_third_call_in_a_day_is_blocked(app, caplog):
    app.post()
    app.post("generate")
    view = app.post("generate")
    assert app.model.calls == 2
    assert view["notice"] == "Check-in limit reached for today" and view["text"]
    assert "Check-in limit reached for today" in caplog.text


def test_c25_seventh_call_in_a_week_is_blocked(app):
    # Sun (brief), Mon (still the brief), Thu (hills): two calls each.
    for day in (date(2025, 1, 12), date(2025, 1, 13), date(2025, 1, 16)):
        app.today = day
        app.post()
        app.post("generate")
        app.post("generate")
    assert app.model.calls == 6
    app.today, app.activities = date(2025, 1, 18), [act("2025-01-18", km=26)]
    view = app.post()
    assert app.model.calls == 6
    assert (view["state"], view["notice"]) == ("limit", "Check-in limit reached for this week")
    app.today = date(2025, 1, 19)  # a new week
    app.post()
    assert app.model.calls == 7


def test_c25_the_cap_holds_when_the_stored_check_in_is_lost(app, monkeypatch):
    """A bug in "once per session" must not get past the database cap."""
    monkeypatch.setattr(checkins, "load", lambda key: None)
    for _ in range(20):
        app.post()
    assert app.model.calls == 2


def test_c25_a_crash_during_the_call_does_not_start_over(app, monkeypatch):
    _weekly_done(app)
    def crash(*args):
        raise SystemExit  # not caught like a model error
    monkeypatch.setattr(checkins, "_call", crash)
    server._refresh_cache_now()
    with pytest.raises(SystemExit):
        checkins.run("auto", server._activity_cache["this_week"], [])
    monkeypatch.undo()
    stored = checkins.load(f"checkin:{db.get_active_race_id()}:session:2025-01-16")
    assert stored["failed"] is True
    assert db.get_config_blob("checkin_lock") is None


def test_c25_a_lock_left_behind_is_taken_over(app):
    stale = {"key": "x", "owner": "dead", "at": time.time() - checkins.LOCK_STALE_S - 1}
    db.set_config_blob("checkin_lock", json.dumps(stale))
    assert app.post()["state"] == "ready"


@pytest.mark.parametrize("setting,action", [("auto", "auto"), ("auto", "generate"), ("on_demand", "auto")])
def test_c25_a_reload_while_writing_waits_and_gets_the_result(app, setting, action):
    """The page reads "pending" and posts again: that request answers when the
    first one is done."""
    _weekly_done(app)
    checkins.set_mode(setting)
    app.model.delay = 1.0
    server._refresh_cache_now()
    current = server._activity_cache["this_week"]
    first = threading.Thread(target=checkins.run, args=("generate", current, []))
    first.start()
    while app.model.calls == 0:
        time.sleep(0.02)
    assert checkins.run(None, current, [])["state"] == "pending"
    assert checkins.run(action, current, [])["state"] == "ready"
    first.join()
    assert app.model.calls == 1


def test_a_check_in_waiting_behind_another_is_made_after_it(app):
    other = {"key": "other", "owner": "x", "at": time.time()}
    db.set_config_blob("checkin_lock", json.dumps(other))
    release = threading.Timer(0.5, db.delete_config_blob, args=("checkin_lock",))
    release.start()
    assert app.post()["state"] == "ready"
    release.join()
    assert app.model.calls == 1


# ── Chat ─────────────────────────────────────────────────────────────────────

def test_talk_to_the_coach_seeds_a_new_chat(app, monkeypatch):
    _weekly_done(app)
    view = app.post()
    sid = app.client.post("/api/checkin/chat", json={"key": view["key"]}).get_json()["session_id"]
    stored = db.get_session(sid)
    assert stored["messages"] == [{"role": "assistant", "content": view["text"]}]

    seen = {}

    def fake_chat(messages, context=None, **kwargs):
        seen.update(messages=messages, context=context)
        return {"reply": "ok", "plan_updated": False, "goal_updated": False}

    monkeypatch.setattr(server, "ai_chat", fake_chat)
    server._invalidate_context_cache()
    sent = stored["messages"] + [{"role": "user", "content": "Rep 3 was hard."}]
    app.client.post("/api/chat", json={"messages": sent, "session_id": sid})
    assert "Hill repeats" in seen["context"] and "Lap data: lap 1" in seen["context"]
    assert [m["role"] for m in seen["messages"]] == ["user", "assistant", "user"]

    app.client.delete(f"/api/sessions/{sid}")
    assert checkins.chat_seed(sid) is None


def test_chat_with_no_check_in_is_unchanged(app, monkeypatch):
    seen = {}
    monkeypatch.setattr(server, "ai_chat", lambda messages, context=None, **kw: seen.update(
        messages=messages) or {"reply": "ok", "plan_updated": False, "goal_updated": False})
    sent = [{"role": "user", "content": "hi"}]
    app.client.post("/api/chat", json={"messages": sent, "session_id": "nope"})
    assert seen["messages"] == sent


def test_another_races_check_in_cannot_be_opened(app):
    assert app.client.post("/api/checkin/chat", json={"key": "checkin:999:week:2025-01-12"}).status_code == 404
    assert app.client.post("/api/checkin/chat", json={"key": "checkin_mode"}).status_code == 404


# ── The plan's Type column ───────────────────────────────────────────────────

def test_the_coachs_weeks_carry_a_type(app):
    planner.write_plan_block([{"sessions": [
        {"day": "Tue", "session": "Intervals", "type": "Quality"},
        {"day": "Wed", "session": "Easy", "type": "nonsense"},
    ]}], "2025-02-02")
    rows = strava.read_plan(date(2025, 2, 2), date(2025, 2, 8))
    assert [r["type"] for r in rows] == ["quality", ""]


def test_renaming_a_session_clears_its_old_type(app):
    strava.update_plan_rows([{"date": "2025-01-16", "field": "Session", "value": "Easy jog"}])
    row = strava.read_plan(TODAY, TODAY)[0]
    assert row["type"] == ""
    strava.update_plan_rows([{"date": "2025-01-16", "field": "Session", "value": "Tempo"},
                             {"date": "2025-01-16", "field": "Type", "value": "quality"}])
    assert strava.read_plan(TODAY, TODAY)[0]["type"] == "quality"


def test_an_imported_plan_without_the_column_still_reads(app):
    db.set_race_config_blob("plan_csv", "Week,Date,Phase,Session,HR_Zone\nW1,2025-01-16,Base,Tempo,Z3\n")
    assert strava.read_plan(TODAY, TODAY)[0]["type"] == ""
    assert checkins.is_quality(strava.read_plan(TODAY, TODAY)[0])


# ── #86: one chat per check-in, rewrites, length ────────────────────────────

def _talk(app, view):
    return app.client.post("/api/checkin/chat", json={"key": view["key"]}).get_json()["session_id"]


def test_talk_to_the_coach_opens_the_same_chat(app):
    _weekly_done(app)
    view = app.post()
    first = _talk(app, view)
    assert _talk(app, view) == first
    assert [s["id"] for s in app.client.get("/api/sessions").get_json()] == [first]


def test_a_deleted_chat_is_replaced(app):
    _weekly_done(app)
    view = app.post()
    first = _talk(app, view)
    app.client.delete(f"/api/sessions/{first}")
    second = _talk(app, view)
    assert second != first and _talk(app, view) == second
    assert checkins.chat_seed(second) and checkins.chat_seed(first) is None


def test_a_rewrite_keeps_the_chat_and_counts_down_to_the_cap(app):
    _weekly_done(app)
    db_day = f"checkin_day:{app.today.isoformat()}"
    for n in (1, 2):  # the brief was made on another day
        db.delete_config_blob(f"{db_day}:{n}")
    view = app.post()
    assert view["rewrites_left"] == 1 and view["day_cap"] == 2
    chat = _talk(app, view)
    rewritten = app.post("generate")
    assert rewritten["text"] != view["text"] and rewritten["rewrites_left"] == 0
    assert _talk(app, rewritten) == chat
    calls = app.model.calls
    refused = app.post("generate")
    assert app.model.calls == calls and refused["text"] == rewritten["text"]


@pytest.mark.parametrize("reply, kept", [
    ("One. Two. Three. Four. Five. Six. Seven. Eight.", "One. Two. Three. Four."),
    ("One. Two. Three. Four. Five. How did it feel? Sleep well?",
     "One. Two. Three. Four. How did it feel?"),
    ("Good. How was it? Next. And your legs? Done.", "Good. How was it? Next. Done."),
    ("You ran 9.5 km, e.g. Tuesday. Pace held at approx. 5 min. Nice! Rest. Extra.",
     "You ran 9.5 km, e.g. Tuesday. Pace held at approx. 5 min. Nice! Rest."),
    ("One.\n\nTwo.\nThree. Four.\n\nFive.", "One.\n\nTwo.\nThree. Four."),
    ("רצת טוב. הקצב נשמר. איך הרגשת?", "רצת טוב. הקצב נשמר. איך הרגשת?"),
    ("All went to plan.", "All went to plan."),
    ("Pace held. Effort stayed in zone. Your avg. HR was 168 on the last rep. Nice work.",
     "Pace held. Effort stayed in zone. Your avg. HR was 168 on the last rep. Nice work."),
    ("One. Two. Three. Peak was max. HR 181 on rep five.",
     "One. Two. Three. Peak was max. HR 181 on rep five."),
    ("One. Two. Three. Up Mt. Meron with Dr. Levi, Avg. HR 150. Five.",
     "One. Two. Three. Up Mt. Meron with Dr. Levi, Avg. HR 150."),
    ("**One.** **Two.** _Three._ **Four.** **Five.** **How was it?** **Again?**",
     "**One.** **Two.** _Three._ **Four.** **How was it?**"),
])
def test_long_replies_are_trimmed_to_whole_sentences(reply, kept):
    assert checkins.trim(reply) == kept


def test_the_stored_check_in_is_the_trimmed_reply(app, monkeypatch):
    _weekly_done(app)
    long = "One. Two. Three. Four. Five. Six?  Seven? Eight."
    monkeypatch.setattr(llm, "completion", lambda *a, **k: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=long))], usage=None))
    assert app.post()["text"] == "One. Two. Three. Four. Six?"


# ── C29: the weekly brief's day, and what it is told ─────────────────────────

def _brief(app):
    """(system prompt, data) of the last model call."""
    messages = app.model.requests[-1][0]
    return messages[0]["content"], messages[1]["content"]


# Every row of #90: opened on, week start, last week's and this week's first days.
@pytest.mark.parametrize("opened,week_start,last_from,this_week", [
    (date(2025, 1, 12), "sunday", "Jan 05", "Jan 12 to Jan 18"),
    (date(2025, 1, 13), "monday", "Jan 06", "Jan 13 to Jan 19"),
])
def test_c29_the_first_day_gets_a_start_of_week_brief(app, opened, week_start, last_from, this_week):
    db.set_config_blob("week_start", week_start)
    app.today, app.activities = opened, []
    view = app.post()
    assert (view["kind"], view["date"], view["state"]) == ("week", opened.isoformat(), "ready")
    system, data = _brief(app)
    assert "start of a training week" in system
    assert f"Today is {opened:%A %b %d %Y}." in system
    assert f"Last week ({last_from} to " in data and f"This week ({this_week})" in data
    assert "Earlier this week" not in data


def test_c29_a_missed_first_day_is_written_for_the_rest_of_the_week(app):
    app.today, app.activities = date(2025, 1, 13), []
    assert app.post()["kind"] == "week"
    system, data = _brief(app)
    assert "rest of a training week" in system and "start of a training week" not in system
    earlier, ahead = data.split("Earlier this week")[1].split("Still ahead, from today")
    assert "missed: Sunday Jan 12: Easy run" in earlier
    assert "Monday Jan 13" in ahead and "Saturday Jan 18" in ahead and "Jan 12" not in ahead


@pytest.mark.parametrize("opened,week_start", [(date(2025, 1, 12), "sunday"),
                                               (date(2025, 1, 13), "monday")])
def test_c29_a_run_that_morning_does_not_replace_the_brief(app, monkeypatch, opened, week_start):
    db.set_config_blob("week_start", week_start)
    # Make that day's session a key one.
    day = opened.isoformat()
    old = next(l for l in PLAN.splitlines() if day in l)
    db.set_race_config_blob("plan_csv", PLAN.replace(old, f"W2,{day},Day,Build,Tempo,10,100,60,Z4,7,,quality"))
    app.today, app.activities = opened, [act(day)]
    assert app.post()["kind"] == "week"
    assert f"done: {opened:%A %b %d}: Tempo" in _brief(app)[1]
    view = app.post()  # the next open: the session check-in
    assert (view["kind"], view["date"], view["state"]) == ("session", day, "ready")
    assert app.model.calls == 2


def test_c29_no_new_brief_once_made(app):
    _weekly_done(app)
    app.today, app.activities = date(2025, 1, 16), []
    assert app.post() is None
    assert app.model.calls == 0


def test_c29_a_reload_while_the_brief_is_written_stays_on_the_brief(app):
    app.model.delay = 1.0
    server._refresh_cache_now()
    current = server._activity_cache["this_week"]
    first = threading.Thread(target=checkins.run, args=("auto", current, []))
    first.start()
    while app.model.calls == 0:
        time.sleep(0.02)
    view = checkins.run(None, current, [])
    first.join()
    assert (view["kind"], view["state"]) == ("week", "pending")


def test_c29_on_demand_still_offers_the_session_first(app):
    app.client.put("/api/checkin/mode", json={"mode": "on_demand"})
    view = app.post()
    assert (view["kind"], view["state"]) == ("session", "offer")


@pytest.mark.parametrize("current,failed", [(None, True), ([], True), (None, False)])
def test_c29_a_session_is_not_missed_when_activities_are_unknown(app, current, failed):
    checkins.run("auto", current, [], failed)
    data = _brief(app)[1].split("Earlier this week")[1]
    assert "not known: Sunday Jan 12" in data and "missed" not in data


def test_c29_coach_notes_carry_the_athletes_date(app):
    app.client.put("/api/checkin/mode", json={"mode": "auto"})
    db.add_coach_note("Hanukkah week, train around it.")
    with db._conn() as conn:  # 23:00 UTC is already the next day in Israel
        conn.execute("UPDATE coach_notes SET created_at = '2024-12-05T23:00:00+00:00'")
    app.post()
    system = _brief(app)[0]
    assert "- Dec 06 2024: Hanukkah week, train around it." in system
    assert "Older notes are background, not this week's news." in system


def _press(app, key):
    server._activity_cache.clear()
    server._range_cache.clear()
    return app.client.post("/api/checkin", json={"action": "generate", "key": key}).get_json()["checkin"]


def _key_session_on_the_first_day(app):
    db.set_race_config_blob("plan_csv", PLAN.replace("Easy run,8,100,50,Z2,3,,easy\nW2,2025-01-13",
                                                     "Tempo,8,100,50,Z4,7,,quality\nW2,2025-01-13"))
    app.today, app.activities = date(2025, 1, 12), [act("2025-01-12")]


def test_c29_rewrite_on_the_brief_rewrites_the_brief(app):
    _key_session_on_the_first_day(app)
    brief = app.post()
    view = _press(app, brief["key"])
    assert (view["kind"], view["key"], view["text"]) == ("week", brief["key"], "Check-in number 2.")
    assert "start of a training week" in _brief(app)[0]
    # Both calls are used: the brief stays, not a limit message in its place.
    view = app.post()
    assert (view["kind"], view["state"], view["text"]) == ("week", "ready", "Check-in number 2.")
    assert app.model.calls == 2


def test_c29_a_retried_brief_is_not_replaced_by_a_limit(app, monkeypatch):
    _key_session_on_the_first_day(app)
    calls = []

    def once_broken(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("model down")
        return app.model(*args, **kwargs)

    monkeypatch.setattr(llm, "completion", once_broken)
    assert app.post()["state"] == "ready"
    view = app.post()
    assert (view["kind"], view["state"], view["notice"]) == ("week", "ready", None)


@pytest.mark.parametrize("key", ["checkin:0:week:2025-01-12", "checkin:{race}:week:2025-01-05",
                                 "checkin:{race}:session:2025-01-12", "nonsense"])
def test_c29_a_press_on_an_old_check_in_makes_no_call(app, key):
    _weekly_done(app)
    _press(app, key.format(race=db.get_active_race_id()))
    assert app.model.calls == 0


def test_c29_get_check_in_on_the_offered_brief_makes_the_brief(app):
    app.client.put("/api/checkin/mode", json={"mode": "on_demand"})
    app.today, app.activities = date(2025, 1, 13), []
    offer = app.post()
    assert (offer["kind"], offer["state"]) == ("week", "offer")
    app.today, app.activities = date(2025, 1, 16), [act("2025-01-16")]  # a session is due now
    view = _press(app, offer["key"])
    assert (view["kind"], view["state"]) == ("week", "ready")


@pytest.mark.parametrize("day,opened", [("2025-01-12", date(2025, 1, 12)),
                                        ("2025-01-12", date(2025, 1, 13))])
def test_c29_the_brief_is_told_about_unplanned_activities(app, day, opened):
    db.set_race_config_blob("plan_csv", PLAN.replace("W2,2025-01-12,Sun,Build,Easy run,8,100,50,Z2,3,,easy\n", ""))
    app.today, app.activities = opened, [act(day, km=21)]
    app.post()
    data = _brief(app)[1]
    assert "Also recorded this week, not a planned session\n- Sunday Jan 12: Running, 21km" in data


def test_c29_a_planned_session_is_not_listed_as_unplanned(app):
    app.today, app.activities = date(2025, 1, 13), [act("2025-01-12")]
    app.post()
    data = _brief(app)[1]
    assert "done: Sunday Jan 12" in data and "Also recorded" not in data
