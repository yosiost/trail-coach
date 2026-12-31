"""Flask API server — runs on localhost:7432 (local) or $PORT (cloud)."""
from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from flask import Flask, jsonify, request, session, redirect, url_for, Response
from dotenv import load_dotenv

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

load_dotenv(Path(__file__).parent / ".env")

from datetime import date, datetime, timedelta
from api.strava import (
    get_this_week, get_full_plan, fetch_activities, week_bounds, get_all_weeks,
    seed_plan_blob_from_file, plan_source, activity_source,
)
from api.chat import (
    chat as ai_chat, chat_stream as ai_chat_stream, load_course,
    seed_course_blob_from_file, course_source, PERSONAS,
)
from api import metrics as chat_metrics
from api import onboarding
from api import persona
from api import language
from api import planner
from api import today as today_view
from api import wellness
from api import checkins
from api import session_types
from api import activity_log, garmin_errors
from api import turns
from api.auth import login_required, init_auth
from api.athlete_time import DEFAULT_ATHLETE_TZ, get_athlete_timezone_name, athlete_today
from api.security import rate_limited, install_security
from api.db import (
    init_db, init_athlete_references, get_coach_notes, get_athlete_references,
    list_sessions, get_session, upsert_session, delete_session,
    init_goals, get_active_goal, update_goal, get_predictions, hms_to_sec, sec_to_hms,
    sync_course_data, init_race_fuel, get_race_fuel,
    heal_onboarded_flag, is_onboarded, get_active_race_id,
    list_races, set_active_race_id, get_goal_by_id, copy_race_data,
    get_config_blob, set_config_blob, get_wellness,
)

app = Flask(__name__, static_folder="frontend", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # 2 MB cap on uploads (plan CSV / course JSON)

# ── Secret key ───────────────────────────────────────────────────────────────
# Sessions are signed with this. Required in production; in debug we mint an
# ephemeral key so local dev works with zero setup (sessions reset on restart).
_DEBUG = os.environ.get("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")
_secret = os.environ.get("SECRET_KEY", "").strip()
if not _secret or _secret == "dev-secret-change-in-prod":
    if _DEBUG:
        _secret = os.urandom(32).hex()
        logging.warning("SECRET_KEY unset — using an ephemeral dev key (sessions reset on restart).")
    else:
        raise RuntimeError(
            "SECRET_KEY is required in production. Generate one with "
            "`python -c \"import secrets; print(secrets.token_hex(32))\"` and set it in the "
            "environment, or set FLASK_DEBUG=1 for local development."
        )
app.secret_key = _secret

init_db()  # always: create tables
# Seed demo data only when explicitly requested (SEED_DEMO_DATA=1). By default a
# fresh install starts empty and goes through onboarding instead of inheriting
# a set of default athlete/goal/course data.
if os.environ.get("SEED_DEMO_DATA", "").strip().lower() in ("1", "true", "yes", "on"):
    init_goals()  # first: creates the active race the race-scoped seeds hang off
    init_athlete_references()
    init_race_fuel()
    sync_course_data()  # heal seeded DBs when course facts change
    onboarding.seed_demo_blobs()  # example plan + course so the demo isn't empty
    if wellness.demo_enabled():
        wellness.seed_demo(athlete_today())
seed_plan_blob_from_file()    # onboarding PR B: migrate the legacy plan CSV into the DB (once)
seed_course_blob_from_file()  # onboarding PR B: migrate the legacy course JSON into the DB (once)
heal_onboarded_flag()  # mark already-configured installs onboarded (skip the setup wizard)

# Auth (password/OAuth login + login_required) and request-side protections
# (rate limiting + secret redaction) live in api/auth.py and api/security.py.
init_auth(app)
install_security(app)

import json
import threading
import time

_CACHE_FILE = Path(__file__).parent / "activity_cache.json"

def _load_cache() -> dict:
    try:
        if _CACHE_FILE.exists():
            return json.loads(_CACHE_FILE.read_text())
    except Exception:
        pass
    return {}

def _save_cache(data: dict) -> None:
    try:
        _CACHE_FILE.write_text(json.dumps(data))
    except Exception:
        pass

_activity_cache: dict = _load_cache()
STRAVA_WEBHOOK_VERIFY_TOKEN = os.environ.get("STRAVA_WEBHOOK_VERIFY_TOKEN", "")
# Garmin's Personal API is pull-only (no webhook), so the current week's cache is
# re-fetched once it is older than this. Strava keeps using its webhook.
ACTIVITY_POLL_SECONDS = int(os.environ.get("ACTIVITY_POLL_SECONDS", "900"))
_refresh_lock = threading.Lock()

_context_cache: dict = {"text": None, "expires_at": 0.0, "race_id": None, "today": None}
_context_lock = threading.Lock()
_CONTEXT_TTL = 60  # seconds
_ATHLETE_REFS_CONTEXT_LIMIT = 20  # cap on athlete_references stuffed into the LLM context


def _invalidate_context_cache() -> None:
    with _context_lock:
        _context_cache["expires_at"] = 0.0


def get_cached_context() -> str:
    return _context_with_meta()[0]


def _context_with_meta() -> tuple[str, dict]:
    """(context, {"context_ms", "context_cached"}) — timing feeds the chat trace."""
    t = time.perf_counter()
    meta = lambda cached: {"context_ms": round((time.perf_counter() - t) * 1000), "context_cached": cached}
    # Keyed by the active race so switching races never serves another race's
    # cached context, even within the TTL. Also keyed by the athlete-local
    # date so a cached "Today:" line is never reused across a date change.
    rid = get_active_race_id()
    today = athlete_today().isoformat()
    with _context_lock:
        if (time.monotonic() < _context_cache["expires_at"]
                and _context_cache["text"] is not None
                and _context_cache["race_id"] == rid
                and _context_cache.get("today") == today):
            return _context_cache["text"], meta(True)
    text = build_context()
    with _context_lock:
        _context_cache["text"] = text
        _context_cache["race_id"] = rid
        _context_cache["today"] = today
        _context_cache["expires_at"] = time.monotonic() + _CONTEXT_TTL
    return text, meta(False)


@app.get("/")
@login_required
def index():
    return app.send_static_file("index.html")


@app.get("/api/strava/webhook")
def strava_webhook_verify():
    mode      = request.args.get("hub.mode")
    challenge = request.args.get("hub.challenge")
    token     = request.args.get("hub.verify_token")
    if mode == "subscribe" and token == STRAVA_WEBHOOK_VERIFY_TOKEN:
        return jsonify({"hub.challenge": challenge})
    return jsonify({"error": "forbidden"}), 403


@app.post("/api/strava/webhook")
def strava_webhook_event():
    event = request.json or {}
    obj_type   = event.get("object_type")
    aspect     = event.get("aspect_type")
    logging.info("Strava webhook received: object_type=%s aspect_type=%s", obj_type, aspect)
    if obj_type == "activity" and aspect in ("create", "update"):
        _refresh_cache_now()  # a failed fetch keeps the known activities
        _invalidate_context_cache()
    return jsonify({"ok": True})


@app.get("/api/weeks")
@login_required
def weeks_list():
    try:
        return jsonify(get_all_weeks())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _refresh_cache_now() -> str | None:
    """Fetch fresh activities from the configured source, update cache, return
    error string or None. A failed fetch keeps the previous activities and is
    counted, so polling retries after a short, growing delay."""
    try:
        start, end = week_bounds(False)
        logging.info("Force-refresh: fetching this-week activities %s – %s", start, end)
        this_week, err = fetch_activities(start, end)
        logging.info("Force-refresh: fetched %d activities, error=%s", len(this_week), err)
        same_week = _activity_cache.get("week_start") == start.isoformat()
        if not (err and same_week):
            _activity_cache["this_week"] = this_week
            _activity_cache["refreshed_at"] = athlete_today().isoformat()
            _activity_cache["week_start"] = start.isoformat()
            _activity_cache["fetch_failed"] = bool(err)  # this_week is unknown, not empty
        _activity_cache["fetch_error"] = err
        _activity_cache["refreshed_ts"] = time.time()
        _activity_cache["failures"] = _activity_cache.get("failures", 0) + 1 if err else 0
        _save_cache(_activity_cache)
        return err
    except Exception as e:
        logging.exception("Force-refresh failed: %s", e)
        return str(e)


def _refresh_if_stale() -> None:
    """Poll a pull-only source (Garmin) when the current-week cache is older
    than ACTIVITY_POLL_SECONDS (sooner after a failed fetch) or belongs to a
    previous week."""
    if activity_source() != "garmin":
        return
    current_start = week_bounds(False)[0].isoformat()
    def stale() -> bool:
        failures = _activity_cache.get("failures", 0)
        wait = (garmin_errors.retry_delay(failures, ACTIVITY_POLL_SECONDS) if failures
                else ACTIVITY_POLL_SECONDS)
        return (_activity_cache.get("week_start") != current_start
                or time.time() - _activity_cache.get("refreshed_ts", 0) > wait)
    if not stale():
        return
    with _refresh_lock:
        if stale():  # another request may have refreshed while we waited
            _refresh_cache_now()


def _cache_status() -> dict:
    """What get_this_week needs to know about the cached current week."""
    return {"fetch_error": _activity_cache.get("fetch_error"),
            "unknown": bool(_activity_cache.get("fetch_failed"))}


@app.get("/api/week")
@login_required
def week():
    start_str = request.args.get("start")
    force     = request.args.get("force") == "1"
    if start_str:
        try:
            from datetime import date as date_cls
            week_start = date_cls.fromisoformat(start_str)
        except ValueError:
            return jsonify({"error": "invalid date"}), 400
        current_start, _ = week_bounds(False)
        is_current = week_start == current_start
        if force and is_current:
            logging.info("Force-refresh requested for current week")
            _refresh_cache_now()
        elif is_current:
            _refresh_if_stale()
        cached = _activity_cache.get("this_week") if is_current else None
        logging.info("week endpoint: start=%s force=%s is_current=%s cache_hit=%s cache_size=%s",
                     start_str, force, is_current, cached is not None, len(cached) if cached else 0)
        try:
            return jsonify(get_this_week(injected_activities=cached, week_start=week_start,
                                         **(_cache_status() if is_current else {})))
        except Exception as e:
            logging.exception("get_this_week failed: %s", e)
            return jsonify({"error": str(e)}), 500
    else:
        # Legacy: ?next=1 still works
        next_week_flag = request.args.get("next") == "1"
        key = "next_week" if next_week_flag else "this_week"
        if force and not next_week_flag:
            _refresh_cache_now()
        elif not next_week_flag:
            _refresh_if_stale()
        cached_activities = _activity_cache.get(key)  # always use cache after refresh
        logging.info("week endpoint (legacy): next=%s force=%s cache_size=%s",
                     next_week_flag, force, len(cached_activities) if cached_activities else 0)
        try:
            return jsonify(get_this_week(next_week_flag, injected_activities=cached_activities,
                                         **({} if next_week_flag else _cache_status())))
        except Exception as e:
            logging.exception("get_this_week (legacy) failed: %s", e)
            return jsonify({"error": str(e)}), 500


_range_cache: dict = {}  # (source, start, end) -> (fetched_at, activities, error)


def _range_activities(start: date, end: date) -> tuple[list[dict], str | None]:
    key = (activity_source(), start.isoformat(), end.isoformat())
    hit = _range_cache.get(key)
    if hit and time.time() - hit[0] < ACTIVITY_POLL_SECONDS:
        return hit[1], hit[2]
    activities, err = fetch_activities(start, end)
    for old in [k for k, v in _range_cache.items() if time.time() - v[0] >= ACTIVITY_POLL_SECONDS]:
        _range_cache.pop(old, None)
    if not err:  # a failure is retried on the next request
        _range_cache[key] = (time.time(), activities, err)
    return activities, err


@app.get("/api/today")
@login_required
def today_dashboard():
    try:
        today = athlete_today()
        force = request.args.get("force") == "1"
        start, end = week_bounds(False)
        source = activity_source()
        if force:
            _range_cache.clear()
            _refresh_cache_now()
        else:
            _refresh_if_stale()

        # Wellness follows the activity sync's cadence. It is pulled here and not
        # in _refresh_cache_now, which the chat context also runs.
        if source == "garmin":
            try:
                wellness.sync(today, 0 if force else ACTIVITY_POLL_SECONDS)
            except Exception as e:
                logging.exception("wellness sync failed: %s", e)
        elif wellness.demo_enabled():
            wellness.seed_demo(today)

        current = history = None
        current_error = history_error = None
        as_of = None
        errors = []
        if source != "none":
            if _activity_cache.get("week_start") == start.isoformat():
                current = _activity_cache.get("this_week")
                current_error = _activity_cache.get("fetch_error")
            else:
                current, current_error = _range_activities(start, end)
            history_start = start - timedelta(weeks=today_view.AVERAGE_WEEKS)
            history, history_error = _range_activities(history_start, start - timedelta(days=1))
            errors += [current_error, history_error]
            # A failed fetch shows what was last saved. The 4-week average stays
            # unknown: a partly saved month would read as a light one.
            if current_error:
                current, as_of = activity_log.last_known(source, start, end)
            if history_error:
                history = None

        since = today - timedelta(days=wellness.HISTORY_NIGHTS - 1)
        rows = get_wellness(since.isoformat(), today.isoformat())
        state = wellness.sync_state() if source == "garmin" else {}

        today_plan = today_view.with_status(today_view.day_plan(today, start), current,
                                            failed=bool(current_error))
        run_done = today_view.run_done(today_plan, current or [])
        yesterday = today - timedelta(days=1)
        if yesterday >= start:
            yesterday_source, yesterday_failed = current, bool(current_error)
        else:
            yesterday_source, yesterday_failed = history, bool(history_error)
            if yesterday_failed:
                yesterday_source, saved_at = activity_log.last_known(
                    source, start - timedelta(days=7), start - timedelta(days=1))
                as_of = as_of or saved_at
        ran = None if yesterday_source is None else today_view.yesterday_runs(today, yesterday_source)
        recovery = wellness.recovery_view(rows, today)
        goal = get_active_goal()
        return jsonify({
            "today": today.isoformat(),
            "goal": {"name": goal["race_name"], "date": str(goal["race_date"])} if goal else None,
            "verdict": today_view.verdict(recovery["metrics"], today_plan),
            "next": today_view.next_session(today_plan, run_done, start),
            "recovery": recovery,
            "wellness": {
                "connected": source == "garmin",
                "demo": any(r["source"] == "demo" for r in rows),
                "has_data": bool(rows),
                "missing": state.get("missing") or [],
                "error": state.get("error"),
            },
            "plan": {
                "today": today_plan,
                "tomorrow": today_view.day_plan(today + timedelta(days=1), start),
                "run_done": run_done,
                "yesterday": today_view.with_status(
                    today_view.day_plan(yesterday, start), yesterday_source, past=True,
                    failed=yesterday_failed),
            },
            # None: unknown. After a failed fetch, no saved run is not "no run".
            "yesterday": None if yesterday_failed and not ran else ran,
            "yesterday_unchecked": yesterday_failed,
            "week": today_view.week_totals(start, current, history),
            "activity_source": source,
            "activity_error": next((e for e in errors if e), None),
            "activity_as_of": as_of,
        })
    except Exception as e:
        logging.exception("today endpoint failed: %s", e)
        return jsonify({"error": str(e)}), 500


def _checkin_activities() -> tuple[list[dict] | None, list[dict] | None, bool]:
    """This and last plan week's activities, None when they can't be known, and
    whether this week's fetch is failing."""
    _refresh_if_stale()
    start, end = week_bounds(False)
    if _activity_cache.get("week_start") == start.isoformat():
        current, err = _activity_cache.get("this_week"), _activity_cache.get("fetch_error")
    else:
        current, err = _range_activities(start, end)
    failed = bool(err)
    if failed:  # what was last saved; nothing saved is unknown
        current = activity_log.last_known(activity_source(), start, end)[0]
    # No saved stand-in for last week: the brief would call unsaved sessions missed.
    previous, err = _range_activities(start - timedelta(days=7), start - timedelta(days=1))
    return current, None if err else previous, failed


def _checkin_response(action: str | None, key: str | None = None):
    try:
        view = None
        if checkins.mode() != "off" and activity_source() != "none":
            view = checkins.run(action, *_checkin_activities(), key=key)
        return jsonify({"checkin": view, "today": athlete_today().isoformat()})
    except Exception as e:
        logging.exception("check-in failed: %s", e)
        return jsonify({"error": str(e)}), 500


@app.get("/api/checkin")
@login_required
def checkin_get():
    """Today's check-in as stored. Never calls the model."""
    return _checkin_response(None)


@app.post("/api/checkin")
@login_required
def checkin_make():
    """"auto" on a Today load, "generate" on a button, with the key of the
    check-in it is on. The model call caps live in api/checkins.py."""
    body = request.get_json(silent=True) or {}
    action, key = body.get("action"), body.get("key")
    if action not in ("auto", "generate"):
        return jsonify({"error": "action must be auto or generate"}), 400
    return _checkin_response(action, key if isinstance(key, str) else None)


@app.post("/api/checkin/chat")
@login_required
def checkin_chat():
    """The chat about a check-in: it opens with its text and knows what it was
    about. The same chat each time, until that one is deleted."""
    def create(session_id, record):
        now = datetime.now(ZoneInfo("UTC")).isoformat()
        label = "Weekly check-in" if record["kind"] == "week" else "Check-in"
        upsert_session(
            session_id=session_id, title=f"{label} · {date.fromisoformat(record['date']):%b %d}",
            messages=[{"role": "assistant", "content": record["text"]}],
            created_at=now, updated_at=now, persona="coach",
        )

    session_id = checkins.open_chat((request.get_json(silent=True) or {}).get("key", ""), create)
    if not session_id:
        return jsonify({"error": "That check-in is no longer available."}), 404
    return jsonify({"ok": True, "session_id": session_id})


@app.get("/api/checkin/mode")
@login_required
def checkin_mode_get():
    return jsonify({"mode": checkins.mode()})


@app.put("/api/checkin/mode")
@login_required
def checkin_mode_set():
    try:
        checkins.set_mode((request.get_json(silent=True) or {}).get("mode", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"mode": checkins.mode()})


@app.get("/api/session-types")
@login_required
def session_types_status():
    """How many plan dates from today on have no Type. Never calls the model."""
    return jsonify({"pending": len(session_types.pending())})


@app.post("/api/session-types/preview")
@login_required
@rate_limited
def session_types_preview():
    """One model call proposing the missing types. Stores none of them."""
    try:
        return jsonify(session_types.preview())
    except session_types.LimitReached as e:
        return jsonify({"error": str(e)}), 429
    except Exception as e:
        logging.warning("session type preview failed: %s", type(e).__name__)
        message = str(e) if isinstance(e, ValueError) else "Couldn't get session types. Try again."
        return jsonify({"error": message}), 502


@app.post("/api/session-types")
@login_required
def session_types_save():
    body = request.get_json(silent=True) or {}
    try:
        written = session_types.save(body.get("race_id"), body.get("days"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    _invalidate_context_cache()
    return jsonify({"saved": len(written), "written": written,
                    "pending": len(session_types.pending())})


@app.get("/api/plan")
@login_required
def plan():
    try:
        return jsonify(get_full_plan())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _format_dur(dur_min: int) -> str:
    h, m = divmod(int(dur_min), 60)
    return f"~{h}h{m:02d}m" if h else f"~{m}m"


def _serialize_fuel(s: dict) -> dict:
    hrs = s["dur_min"] / 60
    return {
        "seg":   s["seg"],
        "dur":   _format_dur(s["dur_min"]),
        "food":  s["food"],
        "carbs": s["carbs"],
        "rate":  round(s["carbs"] / hrs) if hrs else 0,
        "crux":  s["crux"],
        "flag":  s["flag"],
    }


@app.get("/api/race/fuel")
@login_required
def race_fuel():
    try:
        segments = [_serialize_fuel(s) for s in get_race_fuel()]
        total = sum(s["carbs"] for s in segments)
        return jsonify({"segments": segments, "total_carbs": total})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/references")
@login_required
def references():
    """The athlete knowledge base (optionally by category) — powers the Locations view."""
    cat = request.args.get("category")
    try:
        refs = get_athlete_references(cat) if cat else get_athlete_references()
        return jsonify([{"category": r["category"], "name": r["name"], "content": r["content"]}
                        for r in refs if r["category"] != "_meta"])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/course")
@login_required
def course():
    """Serve the athlete's course (DB blob, else legacy file). 404 when unset."""
    data = load_course()
    if not data:
        return jsonify({"error": "no course configured"}), 404
    return jsonify(data)


@app.get("/api/config/status")
@login_required
def config_status():
    """First-run detection for the frontend: is this instance configured yet?"""
    try:
        return jsonify({
            "onboarded":     is_onboarded(),
            "has_goal":      get_active_goal() is not None,
            "has_plan":      len(get_all_weeks()) > 0,
            "has_course":    load_course() is not None,
            "plan_source":   plan_source(),
            "course_source": course_source(),
            "athlete_timezone": get_athlete_timezone_name(),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.put("/api/config/timezone")
@login_required
def config_timezone_set():
    b = request.json or {}
    tz = (b.get("timezone") or "").strip()
    if not tz:
        return jsonify({"error": "timezone is required"}), 400
    try:
        ZoneInfo(tz)
    except Exception:
        return jsonify({"error": f"Unknown timezone: {tz}"}), 400
    set_config_blob("athlete_timezone", tz)
    _invalidate_context_cache()
    return jsonify({"ok": True, "athlete_timezone": tz})


# ── Onboarding (first-run setup wizard) ──────────────────────────────────────

@app.get("/api/onboarding/examples")
@login_required
def onboarding_examples():
    return jsonify(onboarding.list_examples())


@app.post("/api/onboarding/profile")
@login_required
def onboarding_profile():
    b = request.json or {}
    try:
        onboarding.persist_profile(
            name=b.get("name", ""), weight_kg=b.get("weight_kg"),
            height_cm=b.get("height_cm"), max_hr=b.get("max_hr"),
            background=b.get("background", ""), units=b.get("units", "km"),
            week_start=b.get("week_start", "monday"),
        )
        _invalidate_context_cache()
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/onboarding/goal")
@login_required
def onboarding_goal():
    b = request.json or {}
    try:
        g = onboarding.persist_goal(
            race_name=b.get("race_name", ""), race_date=b.get("race_date", ""),
            distance_km=b.get("distance_km", 0), vert_m=b.get("vert_m", 0),
            aspirational_time=b.get("aspirational_time", "0:00"),
            realistic_min_time=b.get("realistic_min_time", "0:00"),
            realistic_max_time=b.get("realistic_max_time", "0:00"),
            notes=b.get("notes", ""),
        )
        _invalidate_context_cache()
        return jsonify({"ok": True, "goal": _serialize_goal(g) if g else None})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/onboarding/plan")
@login_required
def onboarding_plan():
    try:
        if "file" in request.files:
            text = request.files["file"].read().decode("utf-8")
        else:
            b = request.json or {}
            if b.get("skip"):
                return jsonify({"ok": True, "skipped": True})
            text = onboarding.load_example_plan(b["example"]) if b.get("example") else b.get("csv", "")
        n = onboarding.persist_plan(text)
        _invalidate_context_cache()
        return jsonify({"ok": True, "sessions": n})
    except (ValueError, UnicodeDecodeError) as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/onboarding/course")
@login_required
def onboarding_course():
    try:
        b = request.json or {}
        if b.get("skip"):
            return jsonify({"ok": True, "skipped": True})
        if b.get("example"):
            course = onboarding.load_example_course(b["example"])
        elif b.get("minimal"):
            m = b["minimal"]
            course = onboarding.minimal_course(
                m.get("race", ""), m.get("distance_km", 0), m.get("vert_m", 0), m.get("date", ""),
            )
        else:
            course = b.get("course")
        onboarding.persist_course(course)
        _invalidate_context_cache()
        return jsonify({"ok": True})
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400


@app.get("/api/persona/config")
@login_required
def persona_config_get():
    return jsonify(persona.get_persona_config())


@app.post("/api/persona/config")
@login_required
def persona_config_set():
    b = request.json or {}
    try:
        persona.set_persona_config(b.get("persona", ""), b.get("mode", "generic"), b.get("text", ""))
        _invalidate_context_cache()
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


def _content_language_state() -> dict:
    from api import llm
    return {"language": language.content_language(), "languages": list(language.LANGUAGES),
            "model": llm.model_string(), **language.translation_estimate()}


@app.get("/api/content-language")
@login_required
def content_language_get():
    return jsonify(_content_language_state())


@app.put("/api/content-language")
@login_required
def content_language_set():
    try:
        language.set_content_language((request.json or {}).get("language", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    _invalidate_context_cache()
    return jsonify(_content_language_state())


@app.post("/api/content-language/translate")
@login_required
@rate_limited
def content_language_translate():
    """Translate the active race's plan notes. Only ever run on request."""
    try:
        return jsonify({"ok": True, **language.translate_plan_notes()})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Translation failed: {e}"}), 502
    finally:
        _invalidate_context_cache()  # earlier batches may have been saved


@app.post("/api/plan/generate")
@login_required
@rate_limited
def plan_generate():
    """Generate a training plan from the active goal via the configured LLM."""
    try:
        summary = planner.generate_plan()
        _invalidate_context_cache()
        return jsonify({"ok": True, **summary})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Plan generation failed: {e}"}), 502


@app.post("/api/persona/generate")
@login_required
@rate_limited
def persona_generate():
    """Draft a persona methodology from a description via the configured LLM."""
    b = request.json or {}
    try:
        text = persona.generate_methodology(b.get("persona", ""), b.get("description", ""))
        return jsonify({"ok": True, "methodology": text})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Generation failed: {e}"}), 502


@app.post("/api/onboarding/complete")
@login_required
def onboarding_complete():
    b = request.json or {}
    onboarding.complete(
        activity_source=b.get("activity_source", "manual"),
        methodology=b.get("methodology", "generic"),
        methodology_text=b.get("methodology_text", ""),
    )
    _invalidate_context_cache()
    return jsonify({"ok": True, "onboarded": True})


def _serialize_goal(g: dict) -> dict:
    days_to_race = (date.fromisoformat(g["race_date"]) - athlete_today()).days
    return {
        **g,
        "aspirational_time_hms": sec_to_hms(g["aspirational_time_sec"]),
        "realistic_min_hms":     sec_to_hms(g["realistic_min_sec"]),
        "realistic_max_hms":     sec_to_hms(g["realistic_max_sec"]),
        "days_to_race": days_to_race,
    }


def _serialize_prediction(p: dict) -> dict:
    return {
        **p,
        "predicted_time_hms":  sec_to_hms(p["predicted_time_sec"]),
        "confidence_low_hms":  sec_to_hms(p["confidence_low_sec"]),
        "confidence_high_hms": sec_to_hms(p["confidence_high_sec"]),
    }


@app.get("/api/goal")
@login_required
def goal_get():
    g = get_active_goal()
    if not g:
        return jsonify({"error": "no active goal"}), 404
    return jsonify(_serialize_goal(g))


@app.put("/api/goal")
@login_required
def goal_update():
    body = request.json or {}
    g = get_active_goal()
    if not g:
        return jsonify({"error": "no active goal"}), 404
    try:
        fields: dict = {}
        if "aspirational_time" in body:
            fields["aspirational_time_sec"] = hms_to_sec(body["aspirational_time"])
        if "realistic_min_time" in body:
            fields["realistic_min_sec"] = hms_to_sec(body["realistic_min_time"])
        if "realistic_max_time" in body:
            fields["realistic_max_sec"] = hms_to_sec(body["realistic_max_time"])
        if "notes" in body:
            fields["notes"] = body["notes"]
        if body.get("race_name", "").strip():
            fields["race_name"] = body["race_name"].strip()
        if "race_date" in body and body["race_date"]:
            date.fromisoformat(body["race_date"])  # validate YYYY-MM-DD
            fields["race_date"] = body["race_date"]
        if body.get("distance_km") not in (None, ""):
            fields["distance_km"] = float(body["distance_km"])
        if body.get("vert_m") not in (None, ""):
            fields["vert_m"] = int(body["vert_m"])
        updated = update_goal(g["id"], **fields)
        _invalidate_context_cache()
        return jsonify(_serialize_goal(updated))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/goal/predictions")
@login_required
def goal_predictions():
    g = get_active_goal()
    if not g:
        return jsonify([])
    limit = int(request.args.get("limit", 50))
    try:
        return jsonify([_serialize_prediction(p) for p in get_predictions(g["id"], limit=limit)])
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── Races (multi-race: list / switch / create) ───────────────────────────────

@app.get("/api/races")
@login_required
def races_list():
    return jsonify([_serialize_goal(r) for r in list_races()])


@app.post("/api/races/<int:race_id>/activate")
@login_required
def races_activate(race_id: int):
    if not get_goal_by_id(race_id):
        return jsonify({"error": "no such race"}), 404
    set_active_race_id(race_id)
    _invalidate_context_cache()
    return jsonify({"ok": True, "active_race_id": race_id})


@app.post("/api/races")
@login_required
def races_create():
    """Create a new race and make it active. Optionally copy-forward the fuel
    plan and/or training plan from the race that was active before this call."""
    b = request.json or {}
    branch_from = get_active_race_id()  # capture BEFORE create_goal switches active
    try:
        g = onboarding.persist_goal(
            race_name=b.get("race_name", ""), race_date=b.get("race_date", ""),
            distance_km=b.get("distance_km", 0), vert_m=b.get("vert_m", 0),
            aspirational_time=b.get("aspirational_time", "0:00"),
            realistic_min_time=b.get("realistic_min_time", "0:00"),
            realistic_max_time=b.get("realistic_max_time", "0:00"),
            notes=b.get("notes", ""),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    copy = b.get("copy") or {}
    if g and branch_from and branch_from != g["id"]:
        copy_race_data(branch_from, g["id"],
                       fuel=bool(copy.get("fuel")), plan=bool(copy.get("plan")))
    _invalidate_context_cache()
    return jsonify({"ok": True, "goal": _serialize_goal(g) if g else None})


def today_context_line() -> str:
    """Unambiguous, per-turn 'today' line for the LLM context."""
    tz_name = get_athlete_timezone_name()
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_ATHLETE_TZ)
        tz_name = DEFAULT_ATHLETE_TZ
    # uses server.datetime so existing tests monkeypatching server.datetime still work
    now = datetime.now(tz)
    return f"Today: {now.strftime('%A')} {now.date().isoformat()} ({tz_name})"


def build_context() -> str:
    _refresh_if_stale()
    cached_activities = _activity_cache.get("this_week")
    lines = [today_context_line()]
    if _activity_cache.get("refreshed_at"):
        lines.append(f"Activity data last refreshed: {_activity_cache['refreshed_at']}")

    try:
        goal = get_active_goal()
        if goal:
            days_left = (date.fromisoformat(goal["race_date"]) - athlete_today()).days
            lines.append(
                f"Current goal: {goal['race_name']} — {goal['race_date']} ({days_left} days away) · "
                f"{goal['distance_km']}km/{goal['vert_m']}m↑ · "
                f"Aspirational: {sec_to_hms(goal['aspirational_time_sec'])} · "
                f"Realistic band: {sec_to_hms(goal['realistic_min_sec'])}–{sec_to_hms(goal['realistic_max_sec'])}"
            )
    except Exception as e:
        lines.append(f"(could not load goal: {e})")

    try:
        week = get_this_week(injected_activities=cached_activities, **_cache_status())
        if week["activities_unknown"]:
            lines.append(f"Completed activities are unavailable ({week['garmin_error']}). "
                         "Do not treat any session as missed or the done totals as real.")
        elif week["activities_as_of"]:
            lines.append(f"Activities could not be fetched ({week['garmin_error']}); these are the ones "
                         f"saved at {week['activities_as_of']}. A session without one may have been "
                         "done since: do not treat it as missed.")
        lines.append(f"Current week: {week['week_num']} · {week['phase']} · {week['week_label']}")
        s = week["summary"]
        lines.append(f"Week progress: {s['done_km']}/{s['plan_km']} km, {s['done_vert']}/{s['plan_vert']}m↑ ({s['pct']}%)")
        lines.append("")
        lines.append("Sessions this week (use activity_id with get_activity_laps for lap detail):")
        for r in week["rows"]:
            status = r["status"]
            planned = f"{r['planned_km']}km {r['planned_vert']}m↑ {r['planned_zone']}"
            actuals_str = ""
            for a in r.get("actuals", [r["actual"]] if r.get("actual") else []):
                sid = f" [activity_id:{a['id']}]" if a.get("id") else ""
                extra = "" if a.get("counts", True) else " (extra, not this session)"
                actuals_str += (f" → {a.get('label', 'Activity')}{extra}: {a['distance_km']}km {a['elev_gain_m']}m↑ "
                                f"{a['duration_min']}min avg {a['avg_hr']}bpm ({a['zone']}){sid}")
            lines.append(f"  {r['day']} [{status.upper()}] {r['session']} | planned: {planned}{actuals_str}")
    except Exception as e:
        lines.append(f"(could not load week data: {e})")

    try:
        all_weeks = get_all_weeks()
        full_plan = get_full_plan()
        by_week: dict[str, dict] = {}
        for row in full_plan:
            w = row["week"]
            if w not in by_week:
                by_week[w] = {"phase": row["phase"], "km": 0.0, "vert": 0}
            try:
                by_week[w]["km"] += float(row["km"]) if row["km"] else 0
                by_week[w]["vert"] += int(row["vert"]) if row["vert"] else 0
            except (ValueError, TypeError):
                pass
        lines.append("")
        lines.append("Full plan weekly volume (use week_start with get_week_data for session detail):")
        for wk in all_weeks:
            w = wk["week_num"]
            info = by_week.get(w, {})
            lines.append(
                f"  {w} (start:{wk['start']}) {info.get('phase', wk['phase'])}: "
                f"{info.get('km', 0):.0f}km / {info.get('vert', 0)}m↑"
            )
    except Exception as e:
        lines.append(f"(could not load plan overview: {e})")

    try:
        notes = get_coach_notes(limit=8)
        if notes:
            lines.append("")
            lines.append("Persisted coach observations (most recent first):")
            for n in notes:
                lines.append(f"  [{n['created_at'][:10]}] {n['content']}")
    except Exception as e:
        lines.append(f"(could not load coach notes: {e})")

    try:
        refs = get_athlete_references(limit=_ATHLETE_REFS_CONTEXT_LIMIT)
        if refs:
            by_cat: dict[str, list] = {}
            for r in refs:
                if r["category"] == "_meta":
                    continue
                by_cat.setdefault(r["category"], []).append(r)
            lines.append("")
            lines.append("Athlete knowledge base (always authoritative — no need to re-ask athlete):")
            for cat, items in by_cat.items():
                lines.append(f"  [{cat.upper()}]")
                for item in items:
                    lines.append(f"    {item['name']}: {item['content']}")
    except Exception as e:
        lines.append(f"(could not load athlete references: {e})")

    return "\n".join(lines)


@app.post("/api/chat")
@login_required
@rate_limited
def chat():
    body     = request.json or {}
    messages = body.get("messages", [])
    persona  = body.get("persona", "coach")
    if not messages or messages[-1].get("role") != "user":
        return jsonify({"error": "no user message"}), 400
    turn_metrics = chat_metrics.TurnMetrics(persona, PERSONAS, stream=False)
    error = None
    try:
        context, meta = _context_with_meta()
        turn_metrics.context(meta)
        seed = checkins.chat_seed(body.get("session_id"))
        if seed:
            context, messages = checkins.add_to_chat(seed, context, messages)
        result  = ai_chat(messages, context=context, persona=persona, meta=meta, metrics=turn_metrics)
        if result["plan_updated"] or result.get("goal_updated"):
            _invalidate_context_cache()
        return jsonify({
            "reply": result["reply"],
            "plan_updated": result["plan_updated"],
            "goal_updated": result.get("goal_updated", False),
        })
    except Exception as e:
        error = e
        return jsonify({"error": str(e)}), 500
    finally:
        turn_metrics.finish(error)


@app.post("/api/chat/stream")
@login_required
@rate_limited
def chat_stream():
    body     = request.json or {}
    messages = body.get("messages", [])
    persona  = body.get("persona", "coach")
    if not messages or messages[-1].get("role") != "user":
        return jsonify({"error": "no user message"}), 400

    # The client names the turn so it can resume it after a dropped
    # connection (see api/turns.py); older clients send none.
    turn_id = body.get("turn_id")
    if not turns.valid_id(turn_id):
        turn_id = uuid.uuid4().hex

    turn_metrics = chat_metrics.TurnMetrics(persona, PERSONAS, stream=True)
    session_id = body.get("session_id")

    def generate():
        nonlocal messages
        error = None
        try:
            # Built inside the stream so the chat shows this step right away;
            # it can take seconds (Garmin poll, plan + knowledge base reads).
            yield f"data: {json.dumps({'status': 'Reading your training data', 'id': 'ctx'})}\n\n"
            context, meta = _context_with_meta()
            turn_metrics.context(meta)
            seed = checkins.chat_seed(session_id)
            if seed:
                context, messages = checkins.add_to_chat(seed, context, messages)
            yield from ai_chat_stream(
                messages, context=context, persona=persona, meta=meta, metrics=turn_metrics,
                on_plan_updated=_invalidate_context_cache,
                on_goal_updated=_invalidate_context_cache,
            )
        except Exception as e:
            error = e
            logging.exception("chat stream failed: %s", e)
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
        finally:
            turn_metrics.finish(error)

    return _sse_response(turns.follow(turns.start(turn_id, generate)))


@app.get("/api/chat/stream/<turn_id>")
@login_required
def chat_stream_resume(turn_id):
    """Replay a turn from event index `from` and follow it to the end. The
    page calls this when its stream dropped (phone backgrounded the tab)."""
    turn = turns.get(turn_id) if turns.valid_id(turn_id) else None
    if turn is None:
        return jsonify({"error": "This reply is no longer available."}), 404
    start_at = request.args.get("from", default=0, type=int)
    return _sse_response(turns.follow(turn, start_at))


def _sse_response(events):
    return Response(
        events,
        content_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/chat/debug")
@login_required
def chat_debug():
    """What the model saw on the last chat turn: system prompt, live context,
    the conversation window, every tool call with its result, and timings.
    Before any turn (e.g. after a restart) it previews the system prompt and
    context the next turn would send."""
    from api import chat as chat_mod
    trace = chat_mod.last_trace
    if trace is None:
        persona = request.args.get("persona", "coach")
        context, meta = _context_with_meta()
        base, ctx = chat_mod.build_system(persona, context)
        trace = {"preview": True, "persona": persona, "model": chat_mod.llm.model_string(),
                 "system": base, "context": ctx or "", "messages": [], "rounds": [], **meta}
    return jsonify(trace)


@app.get("/api/debug/chat-metrics")
@login_required
def chat_metrics_recent():
    """Sizes and timings of the last chat turns (see api/metrics.py)."""
    return jsonify({"turns": chat_metrics.recent()})


@app.get("/api/sessions")
@login_required
def sessions_list():
    try:
        return jsonify(list_sessions())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/sessions/<session_id>")
@login_required
def session_get(session_id):
    s = get_session(session_id)
    if s is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(s)


@app.post("/api/sessions/<session_id>")
@login_required
def session_upsert(session_id):
    body = request.json or {}
    try:
        upsert_session(
            session_id=session_id,
            title=body.get("title", ""),
            messages=body.get("messages", []),
            created_at=body.get("created_at", ""),
            updated_at=body.get("updated_at", ""),
            persona=body.get("persona", "coach"),
        )
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.delete("/api/sessions/<session_id>")
@login_required
def session_delete(session_id):
    try:
        delete_session(session_id)
        checkins.forget_chat(session_id)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def run(port: int = 7432) -> None:
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7432))
    run(port=port)
