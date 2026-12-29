"""Week tab tiles (#53): the totals from /api/week and when a tile turns light."""
import json
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from api import db, strava

APP_JS = Path(__file__).parents[1] / "frontend/js/app.js"

_PLAN = ("Week,Date,Day,Phase,Session,Distance_km,Vert_m,Duration_min,HR_Zone\n"
         "W1,2026-03-02,Mon,Base,Easy run,8,100,50,Z2\n"
         "W1,2026-03-04,Wed,Base,Hill repeats,10,400,70,Z4\n"
         "W1,2026-03-07,Sat,Base,Long run,20,900,150,Z2\n")
_RUN = {"date": "2026-03-02", "type": "Run", "distance_km": 9, "duration_min": 55,
        "elev_gain_m": 120, "name": "Run", "id": 1}


def _week(monkeypatch, today, **kwargs):
    monkeypatch.setattr(strava, "athlete_today", lambda: today)
    db.create_goal("R", "2026-12-31", 20, 600, 7200, 7000, 8000)
    db.set_race_config_blob("plan_csv", _PLAN)
    return strava.get_this_week(week_start=date(2026, 3, 2), **kwargs)


def test_totals_split_the_week_around_today(monkeypatch):
    week = _week(monkeypatch, date(2026, 3, 4), injected_activities=[_RUN])
    totals = week["totals"]
    assert week["start"] == "2026-03-02"
    assert totals["planned"] == {"time_min": 270, "km": 38, "vert_m": 1400}
    assert totals["before_today"] == {"time_min": 50, "km": 8, "vert_m": 100}
    assert totals["through_today"] == {"time_min": 120, "km": 18, "vert_m": 500}
    assert totals["done"] == {"time_min": 55, "km": 9, "vert_m": 120}


def test_unknown_activities_give_no_done_figures(monkeypatch):
    week = _week(monkeypatch, date(2026, 3, 4), injected_activities=[], unknown=True)
    assert week["totals"]["done"] is None


def _status(done, before, through, planned=100, started=True):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    source = APP_JS.read_text()
    function = source[source.index("function weekTileStatus("):source.index("function weekTiles(")]
    totals = {"done": {"km": done}, "before_today": {"km": before},
              "through_today": {"km": through}, "planned": {"km": planned}}
    script = f"{function}\nconsole.log(JSON.stringify(weekTileStatus({json.dumps(totals)}, 'km', {json.dumps(started)})))"
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize("done,before,through,expected", [
    (80, 100, 100, "under"),      # past week, exactly 20% short
    (81, 100, 100, "on track"),
    (119, 100, 100, "on track"),
    (120, 100, 100, "above"),
    (0, None, None, "on track"),  # nothing due yet
    (10, 10, 40, "on track"),     # today's session not done yet
    (40, 10, 40, "on track"),     # today's session done
    (7, 10, 40, "under"),
    (50, 10, 40, "above"),
])
def test_week_tile_status(done, before, through, expected):
    assert _status(done, before, through) == expected


def test_week_tile_has_no_status_without_something_to_judge():
    assert _status(None, 10, 10) is None
    assert _status(0, None, None, started=False) is None
    assert _status(5, None, None, planned=None) is None


def _node(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout)


def _between(start, end):
    source = APP_JS.read_text()
    return source[source.index(start):source.index(end)]


def test_only_the_first_session_today_is_the_hero():
    rows = [{"day": "Wed", "session": name, "status": "today"} for name in ("Run", "Strength")]
    cards = _node(f"""
        const escHtml = String, ELEVATION = "<svg></svg>", detailView = true;
        let lastWeekData, html;
        const titleEl = {{}}, rangeEl = {{}}, summaryEl = {{}};
        const daysEl = {{ set innerHTML(v) {{ html = v; }} }};
        const weekTiles = () => "", actualLine = () => "", outageLine = () => "";
        {_between("const given =", "function actualLine(")}
        {_between("function weekDay(", "function setDetailView(")}
        renderWeek({{ week_num: "W1", rows: {json.dumps(rows)} }});
        console.log(JSON.stringify(html.split(/(?=<div class="td-(?:hero|card))/)));
    """)
    hero, row = cards
    assert "td-hero" in hero and '<h2 dir="auto">Run</h2>' in hero and "<svg>" in hero
    assert "td-card td-row" in row and "td-hero" not in row and "<svg>" not in row


def test_clearing_the_plan_filter_restores_the_open_weeks():
    rows = [{"week": w, "phase": "Base", "date": d, "session": "Run"}
            for w, d in (("W1", "2026-03-02"), ("W2", "2026-03-09"))]
    opened = _node(f"""
        const planRows = {json.dumps(rows)}, planFilter = {{ value: "" }};
        const planWeeksEl = {{
          innerHTML: "",
          open() {{ return [...this.innerHTML.matchAll(/data-week="(\\w+)" open/g)].map(m => m[1]); }},
          querySelectorAll() {{ return this.open().map(week => ({{ dataset: {{ week }} }})); }},
        }};
        const escHtml = String, fmtDay = String, shortDate = String, dateSpan = String;
        const localToday = () => "2026-03-09", given = v => v;
        {_between("function planWeeks(", "function renderPhases(")}
        {_between("let openWeeks", "function planMessage(")}
        const seen = [];
        const show = q => {{ planFilter.value = q; renderPlan(); seen.push(planWeeksEl.open()); }};
        show("");
        planWeeksEl.innerHTML = planWeeksEl.innerHTML.replace('data-week="W2"', 'data-week="W2" open');
        ["w", "w1", "nothing", ""].forEach(show);
        console.log(JSON.stringify(seen));
    """)
    assert opened == [[], ["W1", "W2"], ["W1"], [], ["W2"]]


def _table(rows, today="2026-03-04", source="garmin"):
    """The default Week view's row markup for each of `rows`."""
    return _node(f"""
        const escHtml = String, escapeHtml = String, localToday = () => "{today}";
        const lastWeekData = {{ source: {json.dumps(source)} }};
        {_between("const SOURCE_LINKS", "function escapeHtml(")}
        {_between("const given =", "function actualLine(")}
        {_between("function weekActual(", "function renderWeek(")}
        console.log(JSON.stringify(plannedActual({json.dumps(rows)}).split(/(?=<div class="wk-row)/).slice(2)));
    """)


def test_week_table_keeps_planned_and_actual_apart(monkeypatch):
    week = _week(monkeypatch, date(2026, 3, 7), injected_activities=[_RUN])
    done, missed, today = _table(week["rows"], today="2026-03-07")
    planned, actual = done.split('<div class="wk-done">')
    assert "8 km" in planned and "100 m↑" in planned and "Z2" in planned and "9 km" not in planned
    assert "✓ Done" in actual and "9 km" in actual and "120 m↑" in actual and "8 km" not in actual
    assert "status-off\">Missed" in missed and "wk-act" not in missed
    # The mark is in the Actual cell, and a day without activities still has an HR cell.
    assert '<div role="cell"><div class="wk-mark status-normal">' in actual
    assert missed.count('role="cell"') == 5
    assert "wk-row today" in today and "Missed" not in today and "—</div>" in today


def test_week_table_stacks_activities_and_marks_extras(monkeypatch):
    ride = dict(_RUN, type="Ride", distance_km=30, id=2, avg_hr=118, zone="Z1")
    second = dict(_RUN, distance_km=4, id=3, avg_hr=150, zone="Z3")
    week = _week(monkeypatch, date(2026, 3, 7), injected_activities=[ride, _RUN, second])
    row = _table(week["rows"])[0]
    assert row.count('class="wk-act') == 3 and row.count("wk-act extra") == 1
    assert row.index("9 km") < row.index("4 km") < row.index("Extra") < row.index("30 km")
    assert "Extra · Ride" in row
    assert "<div>150</div><div>Z3</div>" in row and "<div>118</div><div>Z1</div>" in row


def test_week_table_missed_day_still_lists_an_extra_activity(monkeypatch):
    ride = dict(_RUN, type="Ride", distance_km=30)
    week = _week(monkeypatch, date(2026, 3, 7), injected_activities=[ride])
    row = _table(week["rows"])[0]
    assert "Missed" in row and "Extra" in row and "30 km" in row


def test_week_table_links_each_actual_with_an_id(monkeypatch):
    ride = dict(_RUN, type="Ride", distance_km=30, id=2)
    second = dict(_RUN, distance_km=4, id=3)
    week = _week(monkeypatch, date(2026, 3, 7), injected_activities=[ride, _RUN, second])
    done, missed = _table(week["rows"])[:2]
    assert re.findall(r'href="([^"]+)"', done) == [
        f"https://connect.garmin.com/modern/activity/{i}" for i in (1, 3, 2)]
    assert "Missed" in missed and "<a " not in missed
    assert "strava.com/activities/1" in _table(week["rows"], source="strava")[0]


def test_week_table_does_not_link_an_actual_without_an_id(monkeypatch):
    week = _week(monkeypatch, date(2026, 3, 7), injected_activities=[dict(_RUN, id=None)])
    row = _table(week["rows"])[0]
    assert "9 km" in row and "<a " not in row and "↗" not in row


def test_week_tile_says_nothing_without_a_planned_figure():
    source = APP_JS.read_text()
    assert "No plan figure" not in source
    html = _node(f"""
        const localToday = () => "2026-03-09", fmtMinutes = String;
        {_between("const WEEK_TILES", "const given =")}
        const none = {{ time_min: null, km: null, vert_m: null }};
        console.log(JSON.stringify(weekTiles({{ start: "2026-03-02",
          totals: {{ planned: none, done: none, before_today: none, through_today: none }} }})));
    """)
    assert "td-sub" not in html and "planned" not in html


def test_scripts_do_not_redefine_each_others_functions():
    # The scripts share one global scope: a second definition silently wins.
    names = [n for js in APP_JS.parent.glob("*.js")
             for n in re.findall(r"^(?:async )?function (\w+)", js.read_text(), re.M)]
    assert not {n for n in names if names.count(n) > 1}
