"""Date fields stay inside their grid column on iPhone (#65).

Only pins the CSS: the bug is in iOS Safari, which the tests cannot run.
"""
from pathlib import Path

CSS = (Path(__file__).parents[1] / "frontend/css/style.css").read_text()


def rule(selector):
    return CSS.split("\n" + selector + " {")[1].split("}")[0]


def test_date_inputs_drop_the_ios_look():
    css = rule('input[type="date"]')
    for decl in ("-webkit-appearance: none;", "appearance: none;", "display: block;",
                 "min-width: 0;", "width: 100%;", "box-sizing: border-box;",
                 "height: var(--touch-min);", "text-align: left;"):
        assert decl in css
    assert "text-align: left;" in rule('input[type="date"]::-webkit-date-and-time-value')


def test_form_grid_children_cannot_push_past_their_column():
    assert "min-width: 0;" in rule(".goal-form > *")
