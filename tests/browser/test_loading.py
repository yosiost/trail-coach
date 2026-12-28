"""Cached content, one skeleton, and failures with retry (#72, C7 and C21)."""
from datetime import datetime, timedelta, timezone

import pytest

from conftest import WIDTHS
from serve import TODAY
from test_ui import OVERFLOWING

APIS = {"today": "**/api/today*", "week": "**/api/week?*", "plan": "**/api/plan",
        "chat": "**/api/sessions"}
# Where each screen's content, skeleton and error appear.
BOXES = {"today": "#today-body", "week": "#week-days", "plan": "#plan-weeks", "chat": "#chat-messages"}
NOON = datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=timezone.utc)


def hang(route):
    """Never answer: the request stays pending."""


def show(page, panel):
    page.evaluate("p => switchPanel(p)", panel)


def filled_cache(open_app, width):
    page, errors = open_app(width)
    show(page, "week")
    page.wait_for_selector("#week-days .wk-row")
    page.wait_for_load_state("networkidle")
    with page.expect_response(APIS["today"]) as response:  # switching to Today loads again
        show(page, "today")
    response.value.finished()
    page.wait_for_selector("#btn-refresh-today:not(.refreshing)")
    return page, errors


@pytest.mark.parametrize("width", WIDTHS)
def test_cached_today_and_week_show_before_the_server_answers(open_app, width):
    page, _ = filled_cache(open_app, width)
    page.route("**/api/**", hang)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector("#today-body h1")
    assert page.locator("#btn-refresh-today.refreshing").count() == 1
    assert page.locator("#today-body .skel, #today-body .stale-line").count() == 0
    show(page, "week")
    page.wait_for_selector("#week-days .wk-row")
    assert page.locator("#week-title").inner_text().startswith("Week 2")
    assert page.locator("#btn-refresh-week.refreshing").count() == 1
    assert not page.evaluate(OVERFLOWING)


def test_an_earlier_days_copy_says_so_and_is_not_called_today(open_app):
    page, _ = filled_cache(open_app, 390)
    assert "next · today" in page.locator(".td-hero .td-label").inner_text().lower()
    page.route("**/api/**", hang)
    page.clock.set_fixed_time(NOON + timedelta(days=1))
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".stale-line")
    assert page.locator(".stale-line").inner_text() == "Updated yesterday 12:00"
    labels = [t.lower() for t in page.locator("#today-body .td-label").all_inner_texts()]
    assert not any(t.startswith("next · today") for t in labels), labels
    assert any("yesterday" in t for t in labels), labels
    assert page.locator("#today-body .td-week").count() == 1  # Thursday: the same week
    # Sunday starts a week: last week's totals are not "This week".
    page.clock.set_fixed_time(NOON + timedelta(days=4))
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".stale-line")
    assert page.locator("#today-body .td-week").count() == 0
    assert "this week" not in page.locator("#today-body").inner_text().lower()
    # A new week has no copy of its own: the skeleton, not last week's table.
    page.clock.set_fixed_time(NOON + timedelta(days=7))
    show(page, "week")
    page.wait_for_selector("#week-days .skel")
    assert page.locator("#week-days .wk-row").count() == 0


@pytest.mark.parametrize("width", WIDTHS)
def test_without_a_cache_each_screen_shows_one_skeleton(open_app, width):
    page, _ = open_app(width)
    page.route("**/api/**", hang)
    page.evaluate("localStorage.clear()")
    page.reload(wait_until="domcontentloaded")
    for panel, box in BOXES.items():
        show(page, panel)
        page.wait_for_selector(f"{box} > .skel")
        assert page.locator(f"{box} > .skel").count() == 1, panel
        assert "loading" not in page.locator(f"#panel-{panel}").inner_text().lower(), panel
        assert not page.evaluate(OVERFLOWING), panel


def test_the_page_has_skeletons_before_any_script_runs(open_app):
    page, _ = open_app(390)
    page.route("**/js/**", lambda route: route.abort())
    page.reload()
    assert page.locator("#today-body > .skel").is_visible()


@pytest.mark.parametrize("panel", list(APIS))
def test_c7_a_failure_is_retried_twice_then_offers_retry(open_app, panel):
    page, _ = open_app(390)
    calls = []

    def down(route):
        calls.append(route.request.url)
        route.abort()

    page.route(APIS[panel], down)
    page.evaluate("localStorage.clear()")
    if panel in ("today", "chat"):
        page.reload(wait_until="domcontentloaded")
    if panel != "today":  # Today is already open, and switching to it loads again
        show(page, panel)
    error = page.locator(f"{BOXES[panel]} .load-error")
    error.wait_for(timeout=15000)
    assert "Couldn't load" in error.inner_text()
    # The chat list is also read by the one-time migration check.
    assert len(calls) >= 3 if panel == "chat" else len(calls) == 3
    assert page.locator(f"{BOXES[panel]} .skel").count() == 0
    if panel == "plan":
        assert not page.locator("#plan-filter").is_visible()

    page.unroute(APIS[panel])
    error.get_by_role("button", name="Retry").click()
    error.wait_for(state="detached")
    page.locator(f"{BOXES[panel]} > .skel").wait_for(state="detached")


@pytest.mark.parametrize("panel", ["today", "week"])
def test_c7_a_failed_refresh_keeps_the_cached_data(open_app, panel):
    page, _ = filled_cache(open_app, 390)
    page.route(APIS[panel], lambda route: route.fulfill(status=500, json={"error": "down"}))
    page.reload()
    show(page, panel)
    line = page.locator(f"#panel-{panel} .stale-line")
    line.wait_for(timeout=15000)
    assert "Couldn't refresh." in line.inner_text()
    assert line.get_by_role("button", name="Retry").is_visible()
    assert page.locator(f"#panel-{panel} .td-card").count() > 0
    assert page.locator(f"#panel-{panel} .refreshing").count() == 0
    # It floats: nothing moves when it goes, and the last card can scroll clear of it.
    top = "p => document.querySelector(`#panel-${p} .td-card`).getBoundingClientRect().top"
    with_line = page.evaluate(top, panel)
    page.evaluate("p => document.querySelector(`#panel-${p} .stale-line`).style.display = 'none'", panel)
    assert page.evaluate(top, panel) == with_line
    page.evaluate("p => document.querySelector(`#panel-${p} .stale-line`).style.display = ''", panel)
    page.evaluate("p => document.getElementById(`panel-${p}`).scrollTo(0, 1e6)", panel)
    last = page.locator(f"#panel-{panel} {'.td-card' if panel == 'today' else '.wk-row'}").last
    assert last.bounding_box()["y"] + last.bounding_box()["height"] <= line.bounding_box()["y"]
    page.unroute(APIS[panel])
    line.get_by_role("button", name="Retry").click()
    line.wait_for(state="detached")


def test_a_chat_started_while_the_list_loads_stays_in_it(open_app):
    page, _ = open_app(390)
    held = []
    page.route(APIS["chat"], held.append)
    page.route("**/api/chat*", hang)
    page.reload(wait_until="domcontentloaded")
    show(page, "chat")
    page.fill("#chat-input", "Long run tomorrow?")
    page.click("#chat-send")
    page.wait_for_function("() => _sessions.length === 1")
    held[0].fulfill(json=[])
    page.wait_for_function("() => sessionsState === 'ok'")
    assert page.evaluate("_sessions.map(s => s.id === currentSessionId)") == [True]


def test_the_app_works_when_storage_does_not(open_app):
    page, errors = open_app(390, init_script="""
        Storage.prototype.getItem = Storage.prototype.setItem = () => { throw new Error('blocked'); };""")
    page.wait_for_selector("#today-body h1")
    show(page, "week")
    page.wait_for_selector("#week-days .wk-row")


def test_logout_forgets_the_cache(open_app):
    page, _ = open_app(390)
    page.wait_for_selector("#today-body h1")
    assert page.evaluate("localStorage.getItem('tc.cache.today') !== null")
    page.route("**/api/**", hang)  # so nothing is cached again
    page.goto(page.url.rstrip("/") + "/logout", wait_until="domcontentloaded")
    assert page.evaluate("localStorage.getItem('tc.cache.today')") is None
