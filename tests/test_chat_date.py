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
