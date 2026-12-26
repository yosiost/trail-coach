"""Week tab tiles (#53): the totals from /api/week and when a tile turns light."""
import json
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
        const escHtml = String, ELEVATION = "<svg></svg>", detailView = false;
        let lastWeekData, html;
        const titleEl = {{}}, rangeEl = {{}}, summaryEl = {{}};
        const daysEl = {{ set innerHTML(v) {{ html = v; }} }};
        const weekTiles = () => "", actualLine = () => "";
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
