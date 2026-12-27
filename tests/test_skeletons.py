"""Loading skeletons on the More pages (#60)."""
import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PAGES = ["race", "profile", "course", "trails", "progress"]
LOADERS = {"race": "renderRace", "profile": "renderProfile", "course": "renderCourse",
           "trails": "renderLocations", "progress": "loadProgress"}


def _panel(html, name):
    start = html.index(f'<div id="panel-{name}"')
    end = html.find('<div id="panel-', start + 1)
    return html[start:end]


def _function(source, name):
    return re.search(rf"^async function {name}\(.*?^}}", source, re.M | re.S).group(0)


def test_each_more_page_starts_loading_with_one_skeleton():
    html = (FRONTEND / "index.html").read_text()
    for name in PAGES:
        panel = _panel(html, name)
        assert 'class="page is-loading"' in panel, name
        assert panel.count('class="skel"') == 1, name


def test_loading_hides_the_page_body_and_loaded_hides_the_skeleton():
    css = (FRONTEND / "css" / "style.css").read_text()
    assert ".page.is-loading > :not(.page-header):not(.skel) { display: none; }" in css
    assert ".page:not(.is-loading) > .skel { display: none; }" in css


def test_every_loader_ends_the_loading_state():
    source = (FRONTEND / "js" / "app.js").read_text()
    for name, loader in LOADERS.items():
        assert f'setLoading("{name}", false)' in _function(source, loader), name
    # The course page's error path returns early and must not stay on the skeleton.
    assert _function(source, "renderCourse").count('setLoading("course", false)') == 2


def test_race_page_waits_for_goal_and_fueling():
    body = _function((FRONTEND / "js" / "app.js").read_text(), "renderRace")
    assert body.index("loadGoal()") < body.index("renderRaceFuel()") < body.index('setLoading("race", false)')


def test_race_switch_shows_the_skeletons_again():
    body = _function((FRONTEND / "js" / "app.js").read_text(), "reloadForActiveRace")
    assert all(f'"{name}"' in body for name in PAGES) and "setLoading(p, true)" in body
