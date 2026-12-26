"""Pages under More, Settings and onboarding on the design system (#55)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path(__file__).parents[1] / "frontend"
APP_JS = FRONTEND / "js/app.js"


def _sources():
    files = [FRONTEND / "index.html", *FRONTEND.glob("js/*.js"), *FRONTEND.glob("css/*.css")]
    return {f.name: f.read_text() for f in files}


def test_colours_come_from_the_tokens():
    ground = re.search(r"--ground: (#\w+);", _sources()["tokens.css"]).group(1)
    for name, text in _sources().items():
        if name == "tokens.css":
            continue
        found = set(re.findall(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b|rgba?\(", text))
        # The browser's theme colour cannot read a CSS variable.
        assert found <= ({ground} if name == "index.html" else set()), name


def test_no_left_border_stripes_or_old_colour_names():
    for name, text in _sources().items():
        assert not re.search(r"border-(left|inline-start)", text), name
        assert not re.search(r"var\(--(z[1-5]|bg|surface|border|text|muted|done|missed)\)", text), name


def test_one_accent_button_on_settings():
    html = (FRONTEND / "index.html").read_text()
    settings = html.split('id="panel-settings"')[1].split('id="panel-more"')[0]
    assert settings.count("btn-primary") == 1


def _node(name, call):
    source = APP_JS.read_text()
    functions = "".join(
        re.search(rf"^function {fn}\(.*?^}}$", source, re.M | re.S).group(0) + "\n"
        for fn in ("buildRacePlanFromCourse", name))
    out = subprocess.run(["node", "-e", f"{functions}console.log(JSON.stringify({call}))"],
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_course_markers_name_aid_stations_and_cutoffs():
    course = {"route": "Start → Finish", "cutoffs": [{"point": "Ridge Aid", "time": "10:00"}], "segments": [
        {"name": "Start → Ridge Aid", "from_km": 0, "to_km": 12, "start_alt": 600, "end_alt": 1400},
        {"name": "Ridge Aid → Lake", "from_km": 12, "to_km": 20, "start_alt": 1400, "end_alt": 900},
    ]}
    assert _node("courseMarkers", f"courseMarkers({json.dumps(course)})") == [
        {"km": 12, "alt": 1400, "name": "Ridge", "cutoff": "10:00"},
        {"km": 20, "alt": 900, "name": "Lake", "cutoff": None},
    ]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_shipped_example_course_shows_every_cutoff():
    course = json.loads((FRONTEND.parent / "examples/courses/generic_50k.json").read_text())
    markers = _node("courseMarkers", f"courseMarkers({json.dumps(course)})")
    assert [(m["name"], m["cutoff"]) for m in markers] == [
        ("Ridgeline", "10:00"), ("High Col", "13:30"), ("Lakeside", "16:30"), ("Finish", "19:00")]


def test_form_controls_share_one_token_style():
    css = _sources()["style.css"]
    assert css.count("appearance: none") >= 2 and "accent-color" not in css
    assert not re.search(r"(goal-form|onboarding|persona-editor)[^{}]*:focus[^{}]*\{[^}]*outline: none", css)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_marker_labels_never_overlap_or_leave_the_chart():
    labels = [{"x": x, "width": 80} for x in (0, 20, 40, 60, 300)]
    places = _node("placeLabels", f"placeLabels({json.dumps(labels)}, 0, 320, 3)")
    assert [p["row"] for p in places] == [0, 1, 2, -1, 0]
    assert places[0]["start"] == 0 and places[-1]["start"] == 240


def test_settings_fields_do_not_repeat_their_section_label():
    html = (FRONTEND / "index.html").read_text()
    for field, name in (("sg-timezone", "Athlete timezone (IANA)"), ("sc-language", "Content language"),
                        ("sd-langs", "Dictation languages")):
        assert re.search(rf'id="{field}"[^>]*aria-label="{re.escape(name)}"', html), field
        assert not re.search(rf"<label[^>]*>\s*{re.escape(name)}", html), field


def test_prediction_chart_card_stays_when_there_are_no_predictions():
    source = APP_JS.read_text()
    assert 'closest(".card").hidden' not in source
    html = (FRONTEND / "index.html").read_text()
    assert 'id="prediction-empty"' in html and 'id="prediction-history" hidden' in html
