"""Garmin outages: error messages by HTTP status, retry backoff, and keeping
known activities when a fetch fails."""
import json
import socket
import time
import urllib.error
from datetime import date, timedelta

import pytest

from api import garmin_errors, garmin_personal, strava, wellness

START, END = date(2026, 12, 20), date(2026, 12, 26)

FAILURES = [
    (401, garmin_errors.KEY_REJECTED),
    (403, garmin_errors.MISSING_PERMISSION),
    (429, garmin_errors.RATE_LIMITED),
    (504, garmin_errors.UNAVAILABLE),
    ("timeout", garmin_errors.UNAVAILABLE),
    ("network", garmin_errors.UNAVAILABLE),
]


def _error(kind):
    if kind == "timeout":
        return socket.timeout("timed out")
    if kind == "network":
        return urllib.error.URLError("name resolution failed")
    return urllib.error.HTTPError("u", kind, "x", {}, None)


def _fail(monkeypatch, kind, at="_get_json"):
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "k")
    garmin_personal._token_cache.clear()

    def boom(*args, **kwargs):
        raise _error(kind)

    monkeypatch.setattr(garmin_personal, "_get_access_token", lambda: "t")
    monkeypatch.setattr(garmin_personal, at, boom)


@pytest.mark.parametrize("at", ["_get_access_token", "_get_json"])
@pytest.mark.parametrize("kind,message", FAILURES)
def test_activities_message(monkeypatch, kind, message, at):
    _fail(monkeypatch, kind, at)
    if at == "_get_access_token":  # _get_json is what asks for the token
        monkeypatch.setattr(garmin_personal, "_get_json", lambda *a: garmin_personal._get_access_token())
    assert garmin_personal.fetch_activities(START, END) == ([], message)


@pytest.mark.parametrize("kind,message", FAILURES)
def test_breakdown_message(monkeypatch, kind, message):
    _fail(monkeypatch, kind)
    assert garmin_personal.fetch_activity_breakdown(1) == {"error": message}


@pytest.mark.parametrize("kind,message", FAILURES)
def test_wellness_token_message(monkeypatch, kind, message):
    _fail(monkeypatch, kind, "_get_access_token")
    assert garmin_personal.fetch_wellness(START, END)["error"] == message


@pytest.mark.parametrize("kind,message", FAILURES)
def test_wellness_endpoint_message(monkeypatch, kind, message):
    _fail(monkeypatch, kind)
    got = garmin_personal.fetch_wellness(START, END)
    if kind == 403:  # a missing permission is listed per data type
        assert got["error"] is None and got["missing"] == ["sleep", "HRV", "resting HR"]
    else:
        assert got["error"] == message


def test_backoff_doubles_up_to_the_poll_interval():
    assert [garmin_errors.retry_delay(n, 900) for n in range(1, 7)] == [60, 120, 240, 480, 900, 900]


def test_wellness_sync_backs_off_after_failures(monkeypatch):
    calls = []
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", "k")
    result = {"sleep": None, "hrv": None, "daily": None, "missing": [], "error": garmin_errors.UNAVAILABLE}
    monkeypatch.setattr(garmin_personal, "fetch_wellness", lambda s, e: calls.append(s) or result)
    now = [1_000_000.0]
    monkeypatch.setattr(wellness.time, "time", lambda: now[0])

    def synced_after(seconds):
        now[0] += seconds
        before = len(calls)
        wellness.sync(END, max_age_s=900)
        return len(calls) > before

    assert synced_after(0)
    assert not synced_after(59) and synced_after(2)    # 60 s
    assert not synced_after(119) and synced_after(2)   # 120 s
    result["error"] = None
    assert synced_after(241)
    assert wellness.sync_state()["fails"] == 0
    assert not synced_after(899) and synced_after(2)


@pytest.fixture
def srv(monkeypatch, tmp_path):
    import server
    result = {"value": ([{"id": 1, "date": "x", "type": "running"}], None), "calls": 0}

    def fake_fetch(start, end):
        result["calls"] += 1
        return result["value"]

    monkeypatch.setattr(server, "fetch_activities", fake_fetch)
    monkeypatch.setattr(server, "_CACHE_FILE", tmp_path / "cache.json")
    monkeypatch.setattr(server, "_activity_cache", {})
    monkeypatch.setattr(server, "activity_source", lambda: "garmin")
    return server, result


@pytest.fixture
def client():
    import server
    server.app.config.update(TESTING=True)
    c = server.app.test_client()
    c.post("/login", data={"password": "testpw"})
    return c


def _age(server, seconds):
    server._activity_cache["refreshed_ts"] = time.time() - seconds


def test_failed_poll_retries_with_backoff(srv):
    server, result = srv
    result["value"] = ([], garmin_errors.UNAVAILABLE)
    server._refresh_if_stale()
    for wait in (60, 120, 240):
        calls = result["calls"]
        _age(server, wait - 5)
        server._refresh_if_stale()
        assert result["calls"] == calls
        _age(server, wait + 1)
        server._refresh_if_stale()
        assert result["calls"] == calls + 1
    result["value"] = ([], None)
    server._refresh_cache_now()
    calls = result["calls"]
    _age(server, server.ACTIVITY_POLL_SECONDS - 5)
    server._refresh_if_stale()
    assert result["calls"] == calls and server._activity_cache["failures"] == 0


def test_failed_fetch_after_restart_keeps_saved_activities(srv, monkeypatch):
    server, result = srv
    server._refresh_cache_now()
    saved = server._activity_cache["this_week"]
    monkeypatch.setattr(server, "_activity_cache", server._load_cache())  # restart
    result["value"] = ([], garmin_errors.UNAVAILABLE)
    server._refresh_cache_now()
    assert server._activity_cache["this_week"] == saved
    assert json.loads(server._CACHE_FILE.read_text())["this_week"] == saved


def test_failed_webhook_fetch_keeps_activities(srv, client):
    server, result = srv
    server._refresh_cache_now()
    saved = server._activity_cache["this_week"]
    result["value"] = ([], garmin_errors.UNAVAILABLE)
    client.post("/api/strava/webhook", json={"object_type": "activity", "aspect_type": "create"})
    assert server._activity_cache["this_week"] == saved


def _past_plan(monkeypatch):
    day = (strava.athlete_today() - timedelta(days=1)).isoformat()
    monkeypatch.setattr(strava, "read_plan", lambda s, e: [{
        "date": day, "week": "W1", "phase": "Base", "day": "", "session": "Easy run",
        "km": "8", "vert": "0", "duration": "50", "zone": "Z2", "rpe": "", "notes": ""}])


def test_unknown_week_is_not_shown_as_missed(monkeypatch):
    _past_plan(monkeypatch)
    week = strava.get_this_week(injected_activities=[], fetch_error=garmin_errors.UNAVAILABLE,
                                unknown=True)
    assert week["rows"][0]["status"] == "unknown" and week["activities_unknown"]
    assert week["garmin_error"] == garmin_errors.UNAVAILABLE
    assert strava.get_this_week(injected_activities=[])["rows"][0]["status"] == "missed"


def test_week_endpoint_reports_an_unavailable_source(srv, client):
    server, result = srv
    result["value"] = ([], garmin_errors.UNAVAILABLE)
    start = server.week_bounds(False)[0].isoformat()
    for url in (f"/api/week?start={start}", "/api/week"):
        body = client.get(url).get_json()
        assert body["activities_unknown"] and body["garmin_error"] == garmin_errors.UNAVAILABLE
