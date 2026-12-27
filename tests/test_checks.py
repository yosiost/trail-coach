"""Items of docs/CHECKS.md that the API can prove. Names say which item."""
from datetime import datetime, timezone

import pytest

import server
from api import athlete_time

# Strava calls this without a session; the GET checks a verify token instead.
NO_LOGIN = {"/api/strava/webhook"}

API_CALLS = sorted(
    (method, rule.rule)
    for rule in server.app.url_map.iter_rules()
    if rule.rule.startswith("/api/") and rule.rule not in NO_LOGIN
    for method in rule.methods - {"HEAD", "OPTIONS"})


@pytest.mark.parametrize("method,rule", API_CALLS)
def test_c19_api_route_requires_login(method, rule):
    path = rule.replace("<int:race_id>", "1").replace("<session_id>", "s1").replace("<turn_id>", "t1")
    assert "<" not in path, "give this new URL parameter a sample value"
    response = server.app.test_client().open(path, method=method, json={})
    assert response.status_code == 302 and response.location.endswith("/login")


@pytest.mark.parametrize("zone,expected", [
    ("Asia/Jerusalem", "2025-01-16"),      # already past midnight
    ("America/Los_Angeles", "2025-01-15"),
])
def test_c9_today_is_the_athletes_local_date(monkeypatch, zone, expected):
    instant = datetime(2025, 1, 15, 23, 30, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    monkeypatch.setattr(athlete_time, "datetime", Clock)
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["authed"] = True
    assert client.put("/api/config/timezone", json={"timezone": zone}).status_code == 200
    assert client.get("/api/today").get_json()["today"] == expected
