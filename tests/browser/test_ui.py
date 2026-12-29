"""Items of docs/CHECKS.md that need a real browser. Names say which item."""
import pytest

from conftest import WIDTHS
from serve import ACTIVITIES

PANELS = ["today", "chat", "week", "plan", "race", "profile", "course", "trails",
          "progress", "settings", "more"]

# Nothing may be wider than its box: not the page, not a scroller, and not a box
# that clips (the panels do, so too-wide content is cut off rather than scrolled).
# Text cut short with an ellipsis is on purpose.
OVERFLOWING = """() => [document.documentElement, ...document.body.querySelectorAll('*')]
  .filter(el => {
    const style = getComputedStyle(el);
    return el.clientWidth && el.scrollWidth > el.clientWidth + 1 && style.textOverflow !== 'ellipsis'
      && (el === document.documentElement || style.overflowX !== 'visible');
  })
  .map(el => `${el.tagName.toLowerCase()}#${el.id}.${el.className} ${el.scrollWidth}>${el.clientWidth}`)"""


def show(page, panel):
    page.evaluate("p => switchPanel(p)", panel)
    page.wait_for_load_state("networkidle")
    page.wait_for_function("() => !document.querySelector('.panel.active .is-loading')")
    if panel == "week":
        page.wait_for_selector("#week-days > :not(.skel)")
    if panel == "plan":
        page.wait_for_selector("#plan-weeks > details")
    page.wait_for_timeout(100)  # charts and late layout


@pytest.mark.parametrize("width", WIDTHS)
def test_c1_no_horizontal_overflow(open_app, width):
    page, _ = open_app(width)
    found = {}
    for panel in PANELS:
        show(page, panel)
        if over := page.evaluate(OVERFLOWING):
            found[panel] = over
    assert not found


@pytest.mark.parametrize("width", WIDTHS)
def test_c2_no_console_errors(open_app, width):
    page, errors = open_app(width)
    seen, found = 0, {}
    for panel in ["load", *PANELS]:
        if panel != "load":
            show(page, panel)
        if errors[seen:]:
            found[panel] = errors[seen:]
        seen = len(errors)
    assert not found


def week_row(page, weekday):
    return page.locator("#week-days .wk-row:not(.wk-cols)",
                        has=page.locator(f".wk-mark:text-is('{weekday}')"))


@pytest.mark.parametrize("width", WIDTHS)
def test_c10_week_table_columns(open_app, width):
    page, _ = open_app(width)
    show(page, "week")
    assert page.locator("#week-days [role=columnheader]").all_text_contents() == [
        "Day", "Session", "Planned", "Actual", "HR"]
    monday = week_row(page, "Mon")
    assert "9 km" in monday.locator(".wk-planned").inner_text()
    assert "9.2 km" in monday.locator(".wk-done").inner_text()
    look = "el => [getComputedStyle(el).color, getComputedStyle(el).fontWeight]"
    assert monday.locator(".wk-planned > div").first.evaluate(look) != \
        monday.locator(".wk-link > div:not(.wk-kind)").first.evaluate(look)


@pytest.mark.parametrize("width", WIDTHS)
def test_c11_every_activity_links_to_garmin(open_app, width):
    page, _ = open_app(width)
    show(page, "week")
    for view in ("table", "detail"):
        if view == "detail":
            page.click("#btn-toggle-detail")
        for a in ACTIVITIES:
            link = page.locator(f"#week-days a[href='https://connect.garmin.com/modern/activity/{a['id']}']")
            assert link.count() == 1 and link.is_visible(), f"no Garmin link for {a['id']} in {view} view"


@pytest.mark.parametrize("width", WIDTHS)
def test_c12_missed_and_extra_labels(open_app, width):
    page, _ = open_app(width)
    show(page, "week")
    assert "missed" in week_row(page, "Tue").inner_text().lower()  # CSS upper-cases it
    name = week_row(page, "Mon").locator(".wk-act.extra .wk-kind")
    assert name.inner_text().lower().startswith("extra · resort skiing")
    # The long sport name stays inside its column.
    assert name.evaluate("""el => {
        const box = el.getBoundingClientRect(), cell = el.closest('[role=cell]').getBoundingClientRect();
        return el.scrollWidth <= el.clientWidth + 1 && box.left >= cell.left - 1 && box.right <= cell.right + 1;
    }""")


@pytest.mark.parametrize("width", WIDTHS)
def test_c14_current_week_and_today_highlighted(open_app, width):
    page, _ = open_app(width)
    show(page, "plan")
    current = page.locator("#plan-weeks details.current")
    assert current.count() == 1 and current.get_attribute("data-week") == "W2"
    assert "this week" in current.locator("summary").inner_text().lower()
    current.locator("summary").click()
    today = current.locator(".pl-session", has_text="· Today")
    assert today.count() == 1 and today.is_visible()

    opened = "() => [...document.querySelectorAll('#plan-weeks details[open]')].map(d => d.dataset.week)"
    assert page.evaluate(opened) == ["W2"]
    page.fill("#plan-filter", "long")
    assert page.evaluate(opened) != ["W2"]
    page.fill("#plan-filter", "")
    assert page.evaluate(opened) == ["W2"]


# Records what is drawn on canvases: the chart's cutoff labels exist only there.
SPY = """window.drawn = [];
const fill = CanvasRenderingContext2D.prototype.fillText;
CanvasRenderingContext2D.prototype.fillText = function (text, ...rest) {
  window.drawn.push({ canvas: this.canvas.id, text: String(text) });
  return fill.call(this, text, ...rest);
};"""


def cutoffs(page):
    found = page.evaluate("async () => (await (await fetch('/api/course')).json()).cutoffs")
    assert found, "the demo course has no cutoffs to check"
    return found


@pytest.mark.parametrize("width", WIDTHS)
def test_c16_every_cutoff_on_course_chart(open_app, width):
    page, _ = open_app(width, init_script=SPY)
    show(page, "course")
    page.wait_for_function("() => drawn.some(d => d.canvas === 'course-elevation-chart')")
    labels = page.evaluate("() => drawn.filter(d => d.canvas === 'course-elevation-chart').map(d => d.text)")
    for c in cutoffs(page):
        place = c["point"].removesuffix(" Aid")
        assert f"{place} {c['time']}".upper() in labels, f"{c} is not on the chart"


@pytest.mark.parametrize("width", WIDTHS)
def test_c16_every_cutoff_in_race_table(open_app, width):
    page, _ = open_app(width)
    show(page, "race")
    rows = page.locator("#race-plan-tbody .race-row")
    for i in range(rows.count()):
        rows.nth(i).click()
    shown = page.locator("#race-plan-tbody .race-detail-cut").all_inner_texts()
    for c in cutoffs(page):
        assert any(c["time"] in line for line in shown), f"{c} is not in the race table"


@pytest.mark.parametrize("width", WIDTHS)
def test_tabbar_is_frosted_on_phones_only(open_app, width):
    page, _ = open_app(width)
    bar = page.evaluate("""() => {
      const s = getComputedStyle(document.querySelector('#tabbar'));
      return [s.backdropFilter, s.backgroundColor];
    }""")
    if width < 900:
        assert bar[0] == "blur(24px) saturate(1.6)"
        assert bar[1].endswith("/ 0.78)")
    else:
        assert bar == ["none", "rgb(24, 58, 51)"]  # the rail: opaque tile


def test_check_in_tile_and_talk_to_the_coach(open_app):
    page, errors = open_app(390)
    tile = page.locator(".td-checkin")
    tile.get_by_text("Last week you ran").wait_for()
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    page.evaluate("() => { todayDrawn = ''; paintToday(); }")  # a redraw asks for nothing
    assert tile.is_visible() and not posts
    tile.get_by_role("button", name="Talk to the coach").click()
    page.locator("#panel-chat.active").get_by_text("Last week you ran").wait_for()
    assert [url.rsplit("/", 2)[-2:] for url in posts] == [["checkin", "chat"]]
    assert errors == []


def test_check_in_read_as_pending_is_followed_up(open_app):
    """A reload while a check-in is being written must not leave the tile on
    "Writing…"."""
    page, errors = open_app(390)
    tile = page.locator(".td-checkin")
    tile.get_by_text("Last week you ran").wait_for()
    pending = {"checkin": {"kind": "week", "key": "k", "date": "2025-01-12", "state": "pending",
                           "text": "", "notice": None}, "today": "2025-01-15"}
    page.route("**/api/checkin", lambda route: route.fulfill(json=pending)
               if route.request.method == "GET" else route.continue_())
    page.evaluate("() => loadCheckin()")
    tile.get_by_text("Last week you ran").wait_for()
    assert tile.get_by_text("Writing your check-in").count() == 0
    assert errors == []


@pytest.mark.parametrize("width", WIDTHS)
def test_fill_session_types_preview_cancel_and_save(open_app, width):
    """The model and the save are faked: the server is shared with other tests."""
    page, errors = open_app(width)
    days = [{"date": "2025-01-16", "session": "Hill repeats 8x60 s on the long northern climb",
             "type": "quality", "unsure": True},
            {"date": "2025-01-18", "session": "Long trail run", "type": "", "unsure": True}]
    saved = []

    def types(route):
        if route.request.method == "GET":
            return route.fulfill(json={"pending": 2})
        saved.append(route.request.post_data_json)
        route.fulfill(json={"saved": 1, "pending": 1})

    page.route("**/api/session-types", types)
    page.route("**/api/session-types/preview",
               lambda route: route.fulfill(json={"race_id": 1, "days": days}))
    show(page, "settings")
    fill = page.get_by_role("button", name="Fill session types")
    fill.click()
    selects = page.locator("#settings-types-list select")
    selects.first.wait_for()
    assert selects.count() == 2
    assert page.locator(".types-unsure").count() == 2
    assert [selects.nth(i).input_value() for i in range(2)] == ["quality", ""]
    assert page.evaluate("""() => { const p = document.querySelector('#panel-settings');
      return p.scrollWidth - p.clientWidth; }""") <= 0

    page.get_by_role("button", name="Cancel").click()
    assert selects.count() == 0 and not saved

    fill.click()
    selects.first.wait_for()
    selects.nth(0).select_option("easy")
    page.get_by_role("button", name="Save types").click()
    page.get_by_text("Saved 1 day ✓").wait_for()
    assert saved == [{"race_id": 1, "days": [
        {"date": d["date"], "session": d["session"], "type": t}
        for d, t in zip(days, ["easy", ""])]}]
    assert errors == []
