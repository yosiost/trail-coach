"""Items of docs/CHECKS.md that need a real browser. Names say which item."""
import pytest

from conftest import WIDTHS
from serve import ACTIVITIES

PANELS = ["today", "chat", "week", "plan", "race", "profile", "course", "trails",
          "progress", "settings", "admin", "more"]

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


# The model and the save are faked in these: the server is shared with other tests.
TYPE_DAYS = [{"date": "2025-01-16", "session": "Hill repeats 8x60 s on the long northern climb",
              "type": "quality", "unsure": True},
             {"date": "2025-01-18", "session": "Long trail run", "type": "", "unsure": True}]
PREVIEW = {"race_id": 1, "days": TYPE_DAYS}


@pytest.mark.parametrize("width", WIDTHS)
def test_admin_fills_session_types_after_a_preview(open_app, width):
    page, errors = open_app(width)
    saved = []

    def types(route):
        if route.request.method == "GET":
            return route.fulfill(json={"pending": 2})
        saved.append(route.request.post_data_json)
        written = [{"date": TYPE_DAYS[0]["date"], "session": TYPE_DAYS[0]["session"], "type": "easy"}]
        route.fulfill(json={"saved": 1, "written": written, "pending": 1})

    page.route("**/api/session-types", types)
    page.route("**/api/session-types/preview", lambda route: route.fulfill(json=PREVIEW))
    show(page, "more")
    page.get_by_role("button", name="Admin").click()
    fill = page.get_by_role("button", name="Fill session types")
    fill.click()
    selects = page.locator("#admin-types-list select")
    selects.first.wait_for()
    assert selects.count() == 2
    assert page.locator(".types-unsure").count() == 1  # the other row says "No type"
    assert [selects.nth(i).input_value() for i in range(2)] == ["quality", ""]
    assert not page.evaluate(OVERFLOWING)

    page.get_by_role("button", name="Cancel").click()
    assert selects.count() == 0 and not saved

    fill.click()
    selects.first.wait_for()
    selects.nth(0).select_option("easy")
    show(page, "more")
    show(page, "admin")  # coming back keeps the unsaved preview
    assert selects.nth(0).input_value() == "easy"
    page.get_by_role("button", name="Save types").click()
    page.get_by_text("Saved 1 day ✓").wait_for()
    assert page.locator("#admin-types-list li").all_inner_texts() == [
        "THU, JAN 16\nHill repeats 8x60 s on the long northern climb\nEasy"]
    assert not page.evaluate(OVERFLOWING)
    assert saved == [{"race_id": 1, "days": [
        {"date": d["date"], "session": d["session"], "type": t}
        for d, t in zip(TYPE_DAYS, ["easy", ""])]}]
    assert errors == []


def test_admin_with_nothing_to_fill_has_no_button(open_app):
    page, errors = open_app(390)
    page.route("**/api/session-types", lambda route: route.fulfill(json={"pending": 0}))
    show(page, "admin")
    page.get_by_text("Every session has a type.").wait_for()
    assert not page.locator("#admin-types-fill").is_visible()
    assert errors == []


def test_c7_admin_that_fails_to_load_offers_retry(open_app):
    page, _ = open_app(390)
    page.route("**/api/session-types", lambda route: route.fulfill(status=500, json={"error": "down"}))
    page.evaluate("switchPanel('admin')")
    error = page.locator("#admin-error .load-error")
    error.wait_for(timeout=15000)
    assert not page.locator("#admin-types").is_visible()
    page.unroute("**/api/session-types")
    page.route("**/api/session-types", lambda route: route.fulfill(json={"pending": 1}))
    error.get_by_role("button", name="Retry").click()
    page.get_by_role("button", name="Fill session types").wait_for()
    assert error.count() == 0


def test_admin_drops_a_status_answer_that_arrives_during_the_preview(open_app):
    page, errors = open_app(390)
    status, preview = [], []
    hold_status = False
    page.route("**/api/session-types", lambda route: status.append(route) if hold_status
               else route.fulfill(json={"pending": 2}))
    page.route("**/api/session-types/preview", preview.append)
    show(page, "admin")
    hold_status = True
    show(page, "more")
    show(page, "admin")  # the return visit asks for the status again
    page.get_by_role("button", name="Fill session types").click()
    page.wait_for_timeout(200)
    status[0].fulfill(json={"pending": 2})
    page.wait_for_timeout(500)
    assert page.locator("#admin-types-fill").is_disabled()
    assert page.locator("#admin-types-status").inner_text() == "Reading your plan…"
    assert len(preview) == 1
    preview[0].fulfill(json=PREVIEW)
    page.wait_for_timeout(500)
    assert page.locator("#admin-types-list select").count() == len(PREVIEW["days"])
    assert errors == []


def test_admin_drops_a_preview_from_before_a_race_switch(open_app):
    page, errors = open_app(390)
    held = []
    page.route("**/api/session-types", lambda route: route.fulfill(json={"pending": 2}))
    page.route("**/api/session-types/preview", held.append)
    show(page, "admin")
    page.get_by_role("button", name="Fill session types").click()
    page.wait_for_timeout(200)
    page.evaluate("reloadForActiveRace()")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(500)
    held[0].fulfill(json=PREVIEW)
    page.wait_for_timeout(500)
    assert page.locator("#admin-types-list select").count() == 0
    assert page.get_by_role("button", name="Fill session types").is_enabled()
    assert errors == []


@pytest.mark.parametrize("state, button, hint", [
    ("offer", "Get check-in", "Writes a short comment from your data."),
    ("error", "Retry", "Tries to write it again."),
])
def test_every_button_that_calls_the_model_has_a_hint(open_app, state, button, hint):
    page, errors = open_app(390)
    page.locator(".td-checkin").get_by_text("Last week you ran").wait_for()
    page.evaluate("""s => showCheckin({today: "2025-01-15", checkin: {kind: "session", key: "k",
        date: "2025-01-15", state: s, text: "", notice: null}})""", state)
    tile = page.locator(".td-checkin")
    assert tile.get_by_role("button", name=button).is_visible()
    assert tile.get_by_text(hint).is_visible()
    assert not errors


def test_rewrite_asks_first_and_stops_at_the_cap(open_app):
    """The check-in and the model call are faked: the server is shared."""
    page, errors = open_app(390)
    tile = page.locator(".td-checkin")
    tile.get_by_text("Last week you ran").wait_for()

    def view(text, left):
        return {"checkin": {"kind": "session", "key": "k", "date": "2025-01-15", "state": "ready",
                            "text": text, "notice": None, "rewrites_left": left, "day_cap": 2},
                "today": "2025-01-15"}

    posts = []

    def handle(route):
        if route.request.method == "POST":
            posts.append(route.request.post_data_json)
            route.fulfill(json=view("The new text.", 0))
        else:
            route.fulfill(json=view("The old text.", 1))

    page.route("**/api/checkin", handle)
    page.evaluate("() => loadCheckin()")
    tile.get_by_text("Writes a new check-in from the same data.").wait_for()
    assert tile.get_by_text("Opens a chat about this session. Same chat each time.").is_visible()
    tile.get_by_role("button", name="Rewrite").click()
    tile.get_by_text("Write this check-in again? Uses 1 of today's 2.").wait_for()
    tile.get_by_role("button", name="Cancel").click()
    assert not posts and tile.get_by_text("The old text.").is_visible()
    tile.get_by_role("button", name="Rewrite").click()
    tile.get_by_role("button", name="Rewrite").click()
    tile.get_by_text("The new text.").wait_for()
    assert posts == [{"action": "generate", "key": "k"}]
    assert tile.get_by_role("button", name="Rewrite").is_disabled()
    assert tile.get_by_text("No rewrites left today").is_visible()
    assert errors == []
