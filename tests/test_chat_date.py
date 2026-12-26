"""#29 — coach must see an unambiguous, timezone-aware 'today' line every turn."""
from datetime import datetime
from zoneinfo import ZoneInfo

from api import chat as chat_mod
from api.db import set_config_blob
import server


def test_today_context_line_default_is_asia_jerusalem(monkeypatch):
    # Default (no config) -> Asia/Jerusalem, includes weekday + date + tz.
    monkeypatch.delenv("ATHLETE_TIMEZONE", raising=False)
    # Fix the clock: 2026-12-22 08:55 in Jerusalem is a Tuesday.
    fake_now = datetime(2026, 12, 22, 8, 55, tzinfo=ZoneInfo("Asia/Jerusalem"))
    monkeypatch.setattr(server, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: fake_now)}))
    line = server.today_context_line()
    assert line == "Today: Tuesday 2026-12-22 (Asia/Jerusalem)"


def test_today_context_line_respects_configured_timezone(monkeypatch):
    set_config_blob("athlete_timezone", "America/New_York")
    # 2026-12-22 02:30 UTC = 2026-12-21 21:30 in New York (EST, UTC-5) — still Monday there.
    fake_now = datetime(2026, 12, 22, 2, 30, tzinfo=ZoneInfo("UTC"))
    real_dt = datetime

    class FakeDatetime:
        @staticmethod
        def now(tz=None):
            # server passes tz=ZoneInfo(name); respect it by converting fake_now
            return fake_now.astimezone(tz) if tz else fake_now

        @staticmethod
        def strptime(*a, **k):
            return real_dt.strptime(*a, **k)

    monkeypatch.setattr(server, "datetime", FakeDatetime)
    line = server.today_context_line()
    assert line == "Today: Monday 2026-12-21 (America/New_York)"


def test_build_context_starts_with_today_line(monkeypatch):
    monkeypatch.setenv("ATHLETE_TIMEZONE", "Asia/Jerusalem")
    fake_now = datetime(2026, 12, 22, 9, 0, tzinfo=ZoneInfo("Asia/Jerusalem"))

    class FakeDatetime:
        @staticmethod
        def now(tz=None):
            return fake_now.astimezone(tz) if tz else fake_now

    monkeypatch.setattr(server, "datetime", FakeDatetime)
    # avoid real activity refresh/network
    monkeypatch.setattr(server, "_refresh_if_stale", lambda: None)
    server._activity_cache["this_week"] = []
    ctx = server.build_context()
    first = ctx.splitlines()[0]
    assert first == "Today: Tuesday 2026-12-22 (Asia/Jerusalem)"


def test_system_prompt_tells_model_not_to_infer_date_from_history():
    base, _ctx = chat_mod.build_system("coach", "Today: Tuesday 2026-12-22 (Asia/Jerusalem)")
    assert "Never infer" in base
    assert "earlier messages" in base
    assert "Today" in base


def _fake_clock(fake_now):
    """Fake datetime whose now(tz) converts a fixed UTC instant into tz."""
    real_dt = datetime

    class FakeDatetime:
        @staticmethod
        def now(tz=None):
            return fake_now.astimezone(tz) if tz else fake_now

        @staticmethod
        def strptime(*a, **k):
            return real_dt.strptime(*a, **k)

    return FakeDatetime


# 2026-12-22 23:30 UTC = 2026-12-23 01:30 in Asia/Jerusalem (next day locally).
_UTC_MIDNIGHT_CLOCK = _fake_clock(datetime(2026, 12, 22, 23, 30, tzinfo=ZoneInfo("UTC")))


def _patch_athlete_clock(monkeypatch, tz="Asia/Jerusalem"):
    set_config_blob("athlete_timezone", tz)
    monkeypatch.setattr(server, "datetime", _UTC_MIDNIGHT_CLOCK)
    import api.athlete_time as at
    monkeypatch.setattr(at, "datetime", _UTC_MIDNIGHT_CLOCK)


def test_serialize_goal_days_to_race_uses_athlete_timezone(monkeypatch):
    """#33: 23:30 UTC is already the next day in Asia/Jerusalem, so days-to-race
    must be computed from the athlete's local date, not server UTC."""
    monkeypatch.setenv("ATHLETE_TIMEZONE", "Asia/Jerusalem")
    _patch_athlete_clock(monkeypatch)

    g = {
        "id": 1, "race_name": "Test", "race_date": "2026-12-30",
        "distance_km": 50, "vert_m": 2000,
        "aspirational_time_sec": 36000, "realistic_min_sec": 36000, "realistic_max_sec": 39600,
        "notes": "",
    }
    out = server._serialize_goal(g)
    # athlete-local today is 2026-12-23 in Jerusalem, so 30-23 = 7 days (not 8).
    assert out["days_to_race"] == 7


def test_build_context_goal_days_and_refreshed_at_use_athlete_timezone(monkeypatch):
    """#33: goal countdown and 'last refreshed' stamp use athlete-local date."""
    from api import db as dbmod

    _patch_athlete_clock(monkeypatch)
    monkeypatch.setattr(server, "_refresh_if_stale", lambda: None)
    server._activity_cache["this_week"] = []
    server._activity_cache["refreshed_at"] = "2026-12-23"  # as stamped locally

    dbmod.init_goals()
    dbmod.update_goal(dbmod.get_active_goal()["id"], race_date="2026-12-30")

    server._invalidate_context_cache()
    ctx = server.build_context()
    assert "Today: Wednesday 2026-12-23 (Asia/Jerusalem)" in ctx
    assert "(7 days away)" in ctx
    assert "Activity data last refreshed: 2026-12-23" in ctx


def test_refresh_cache_stamps_athlete_local_date(monkeypatch):
    """#33: refreshed_at uses athlete-local date on force/stale refresh and webhook."""
    from datetime import date

    _patch_athlete_clock(monkeypatch)
    monkeypatch.setattr(server, "week_bounds", lambda _n=False: (date(2026, 12, 21), date(2026, 12, 27)))
    monkeypatch.setattr(server, "fetch_activities", lambda s, e: ([], None))
    server._activity_cache.clear()
    server._refresh_cache_now()
    assert server._activity_cache["refreshed_at"] == "2026-12-23"

    server._activity_cache.clear()
    with server.app.test_request_context("/api/strava/webhook", method="POST",
                                         json={"object_type": "activity", "aspect_type": "create"}):
        server.strava_webhook_event()
    assert server._activity_cache["refreshed_at"] == "2026-12-23"


def test_week_bounds_and_this_week_use_athlete_timezone(monkeypatch):
    """#33: the week engine's 'today' rolls over at athlete midnight, not UTC."""
    from datetime import date
    from api import strava as strava_mod

    _patch_athlete_clock(monkeypatch)
    # 2026-12-23 is a Wednesday -> Sunday week starts 2026-12-20.
    assert strava_mod.week_bounds()[0] == date(2026, 12, 20)
    monkeypatch.setattr(strava_mod, "read_plan", lambda s, e: [
        {"date": "2026-12-23", "day": "Wed", "week": "1", "phase": "Base",
         "session": "Easy Run", "km": "10", "vert": "100", "duration": "", "zone": "Z2", "rpe": "3", "notes": ""},
    ])
    week = strava_mod.get_this_week(injected_activities=[])
    assert week["rows"][0]["status"] == "today"


def test_planner_default_start_uses_athlete_timezone(monkeypatch):
    """#33: plan prompt fallback start date uses athlete-local today."""
    from api import planner

    _patch_athlete_clock(monkeypatch)
    msgs = planner._build_messages(
        {"race_name": "Test", "race_date": "2027-04-01", "distance_km": 50, "vert_m": 2000},
        weeks=8, course=None,
    )
    assert "starting the week of 2026-12-23" in msgs[1]["content"]
