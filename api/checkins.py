"""Coach check-ins: a short comment after a key session, and a weekly brief.

Fixed rules decide which day gets one; the model only writes the text. A
check-in is made once, stored in config_blobs and shown from there.

Every model call is guarded on its own, whatever the rules above it decide:
a cap per day and per week held in the database, one generation at a time, and
a "failed" record written before the call, so a check-in that crashes half-way
is never started again without a button press.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from api import activity_types, language, llm, metrics as chat_metrics
from api import chat as chat_mod
from api import today as today_view
from api.athlete_time import athlete_today, get_athlete_timezone_name
from api.db import (
    delete_config_blob, delete_session, get_active_race_id, get_session, get_athlete_references, get_coach_notes,
    get_config_blob, insert_config_blob, replace_config_blob, set_config_blob,
)
from api.strava import read_plan, week_bounds

MODES = ("auto", "on_demand", "off")
_MODE_KEY = "checkin_mode"

DAY_CAP = 2
WEEK_CAP = 6
AUTO_ATTEMPTS = 2       # the call and one retry
CALL_TIMEOUT_S = 45
LOCK_STALE_S = 180      # longer than every attempt of one generation together
WAIT_S = 100            # how long a second request waits for the first
_LOCK_KEY = "checkin_lock"
_MAX_TOKENS = 1024
_MAX_ACTIVITIES = 3
# Waiting holds a server thread, so only a few requests may do it at once.
_waiters = threading.BoundedSemaphore(2)

LIMIT_DAY = "Check-in limit reached for today"
LIMIT_WEEK = "Check-in limit reached for this week"
FAILED = "Couldn't write your check-in."


def mode() -> str:
    value = get_config_blob(_MODE_KEY)
    return value if value in MODES else "auto"


def set_mode(value: str) -> None:
    if value not in MODES:
        raise ValueError(f"mode must be one of: {', '.join(MODES)}")
    set_config_blob(_MODE_KEY, value)


# ── Which days get a check-in ────────────────────────────────────────────────

def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _is_rest(row: dict) -> bool:
    return activity_types.is_rest_session(row["session"], row["km"], row["duration"])


def _is_run_session(row: dict) -> bool:
    cats = activity_types.session_categories(row["session"])
    return activity_types.RUN in cats and not cats & {activity_types.BIKE, activity_types.CROSS}


def is_quality(row: dict) -> bool:
    """The plan's Type when it has one; without it, HR zone 3 or higher on foot."""
    if _is_rest(row):
        return False
    kind = str(row.get("type") or "").strip().lower()
    if kind:
        return kind == "quality"
    zones = [int(z) for z in re.findall(r"(?<!\d)[1-5](?!\d)", str(row.get("zone") or ""))]
    on_foot = activity_types.session_categories(row["session"]) & {activity_types.RUN, activity_types.HIKE}
    return bool(zones) and max(zones) >= 3 and bool(on_foot)


def _longest_run(week_rows: list[dict]) -> dict | None:
    """The row typed "long"; without one, the longest run by km, or by time
    when some of the week's runs are planned by duration only."""
    sessions = [r for r in week_rows if not _is_rest(r)]
    candidates = [
        r for r in sessions
        if str(r.get("type") or "").strip().lower() == "long"
        and not activity_types.session_categories(r["session"]) & {activity_types.BIKE, activity_types.CROSS}
    ] or [r for r in sessions
          if _is_run_session(r) and (_num(r["km"]) > 0 or _num(r["duration"]) > 0)]
    if not candidates:
        return None
    if all(_num(r["km"]) > 0 for r in candidates):
        return max(candidates, key=lambda r: _num(r["km"]))
    # A row with only km counts as 7 minutes a km.
    return max(candidates, key=lambda r: _num(r["duration"]) or _num(r["km"]) * 7)


def key_sessions(week_rows: list[dict]) -> dict[str, dict]:
    """date -> the key session planned that day: quality sessions, and the
    long run of the week."""
    keys = {r["date"]: r for r in week_rows if is_quality(r)}
    longest = _longest_run(week_rows)
    if longest:
        keys.setdefault(longest["date"], longest)
    return keys


# ── Stored check-ins ─────────────────────────────────────────────────────────

def _key(kind: str, day: str) -> str:
    return f"checkin:{get_active_race_id() or 0}:{kind}:{day}"


def load(key: str) -> dict | None:
    """The stored check-in under `key`, for the active race only."""
    if not str(key).startswith(f"checkin:{get_active_race_id() or 0}:"):
        return None
    try:
        record = json.loads(get_config_blob(key) or "null")
    except json.JSONDecodeError:
        return None
    return record if isinstance(record, dict) else None


def _save(key: str, record: dict) -> None:
    # A rewrite keeps the chat, even one opened while it was being written.
    chat_id = (load(key) or {}).get("chat_id")
    if chat_id:
        record = {**record, "chat_id": chat_id}
    set_config_blob(key, json.dumps(record))


# ── Length ───────────────────────────────────────────────────────────────────

MAX_SENTENCES = 4
MAX_QUESTIONS = 1
# End punctuation and space, unless the text goes on in lower case or the dot
# belongs to an abbreviation or a list number; a blank line also ends one.
# "min." is left out: it ends sentences more often than not.
_ABBREVIATIONS = ("e.g", "i.e", "vs", "approx", "avg", "max", "ca", "no",
                  "st", "mt", "dr")
_SENTENCE_END = re.compile(
    r"""(?:(?<=[.!?…])|(?<=[.!?…]["'”)*_])|(?<=[.!?…][*_]{2}))"""
    + "".join(rf"(?<!\b(?i:{re.escape(a)})\.)" for a in _ABBREVIATIONS)
    + r"""(?<!^\d\.)(\s+)(?![a-z\s])|(\n\s*\n)""",
    re.MULTILINE)


def trim(text: str) -> str:
    """The first MAX_SENTENCES statements and the first question, in order.
    Whole sentences only."""
    parts = _SENTENCE_END.split(text.strip())
    kept, statements, questions = [], 0, 0
    gap = ""
    for i in range(0, len(parts), 3):
        sentence = parts[i]
        if sentence.rstrip("\"'”)*_").endswith("?"):
            questions += 1
            keep = questions <= MAX_QUESTIONS
        else:
            statements += 1
            keep = statements <= MAX_SENTENCES
        if keep:
            kept += [gap if kept else "", sentence]
        if i + 1 < len(parts):
            gap = parts[i + 1] or parts[i + 2]
    return "".join(kept)


# ── What is due ──────────────────────────────────────────────────────────────

def _week_rows(start: date) -> list[dict]:
    return read_plan(start, start + timedelta(days=6))


def _done_activities(row: dict, activities: list[dict] | None) -> list[dict]:
    """The day's activities of the session's sport."""
    return [a for a in activities or []
            if a.get("date") == row["date"]
            and activity_types.matches_session(a.get("type", ""), row["session"])]


def _session_row(day: date) -> tuple[dict | None, bool]:
    """(the key session planned on `day`, whether `day` is in this week)."""
    week_start = week_bounds(False)[0]
    this_week = day >= week_start
    start = week_start if this_week else week_start - timedelta(days=7)
    return key_sessions(_week_rows(start)).get(day.isoformat()), this_week


def _session_item(day: date, current, previous, stored_only: bool) -> dict | None:
    key = _key("session", day.isoformat())
    item = {"kind": "session", "key": key, "date": day.isoformat(), "record": load(key)}
    if item["record"]:
        return item
    if stored_only:
        return None
    row, this_week = _session_row(day)
    acts = _done_activities(row, current if this_week else previous) if row else []
    return {**item, "row": row, "activities": acts} if acts else None


def due(current: list[dict] | None, previous: list[dict] | None,
        fetch_failed: bool = False) -> dict | None:
    """The one check-in Today should show, stored or still to be made.

    `current` and `previous` are this and last plan week's activities, or None
    when unknown: nothing new is made from unknown activities. While this
    week's fetch is failing (`current` is then the saved records) no new session
    check-in is offered, as its laps can't be fetched.

    In Auto mode a week without a brief gets it first, so that a session done
    before the app was opened doesn't take its place. Otherwise: today's
    session, then the weekly brief on the day it is made, then yesterday's
    session and last the older brief, both until a run is recorded today."""
    today = athlete_today()
    week_start = week_bounds(False)[0]
    yesterday = today - timedelta(days=1)

    week_key = _key("week", week_start.isoformat())
    record = load(week_key)
    weekly = {"kind": "week", "key": week_key, "date": week_start.isoformat(), "record": record}
    to_make = (record is None and previous is not None
               and bool(_week_rows(week_start) or _week_rows(week_start - timedelta(days=7))))
    if to_make:
        weekly.update(previous=previous, current=current, fetch_failed=fetch_failed)
    # A brief being written stays on screen until it is done.
    if (to_make and mode() == "auto" and calls_left()) \
            or _lock_holder(get_config_blob(_LOCK_KEY)) == week_key:
        return weekly

    found = _session_item(today, current, previous, fetch_failed)
    if found:
        # With no call left to write it, today's brief stays rather than a limit message.
        if (not found["record"] and record and record.get("text")
                and record.get("made_on") == today.isoformat() and not calls_left()):
            return weekly
        return found
    if to_make or (record and record.get("made_on") == today.isoformat()):
        return weekly

    run_today = any(a.get("date") == today.isoformat()
                    and activity_types.category(a.get("type", "")) == activity_types.RUN
                    for a in current or [])
    if run_today:
        return None
    found = _session_item(yesterday, current, previous, fetch_failed)
    if found:
        return found
    if record and record.get("made_on") == yesterday.isoformat():
        return weekly
    return None


# ── What the model is given ──────────────────────────────────────────────────

def _day_label(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%A %b %d")


def _planned_line(row: dict) -> str:
    parts = [f"{_day_label(row['date'])}: {row['session']}"]
    for label, value in (("type", row.get("type")), ("km", row.get("km")),
                         ("climbing m", row.get("vert")), ("minutes", row.get("duration")),
                         ("HR zone", row.get("zone")), ("RPE", row.get("rpe")),
                         ("notes", row.get("notes"))):
        if value not in (None, "", "0"):
            parts.append(f"{label} {value}")
    return " · ".join(parts)


def _session_input(row: dict, activities: list[dict]) -> str | None:
    """Plan and laps of one session, or None without lap data: a check-in is
    never judged from whole-activity averages."""
    blocks = [f"Planned session\n{_planned_line(row)}"]
    with_laps = 0
    for a in activities[:_MAX_ACTIVITIES]:
        if not a.get("id"):
            continue
        laps, has_laps = chat_mod._activity_laps(a["id"])
        if not has_laps:
            logging.warning("check-in: no lap data for activity %s: %s", a["id"], laps)
            continue
        with_laps += 1
        blocks.append(
            f"Recorded: {activity_types.label(a.get('type', ''))}, {a.get('distance_km')}km, "
            f"{a.get('elev_gain_m')}m climbing, {a.get('duration_min')}min\n{laps}")
    return "\n\n".join(blocks) if with_laps else None


def _so_far_line(row: dict, today: date, current: list[dict] | None, fetch_failed: bool) -> str:
    """A session of this week, marked when its day is past or it is done."""
    day = date.fromisoformat(row["date"])
    if day > today or _is_rest(row):
        state = ""
    elif _done_activities(row, current):
        state = "done: "
    elif day == today:
        state = ""
    else:
        # Without a successful fetch, an activity we don't have is not a miss.
        state = "not known: " if current is None or fetch_failed else "missed: "
    return f"- {state}{_planned_line(row)}"


def _unplanned(rows: list[dict], current: list[dict] | None, start: date, today: date) -> list[str]:
    """This week's activities that no planned session accounts for."""
    planned = [a for r in rows if not _is_rest(r) for a in _done_activities(r, current)]
    return [
        f"- {_day_label(a['date'])}: {activity_types.label(a.get('type', ''))}, {a.get('distance_km')}km, "
        f"{a.get('elev_gain_m')}m climbing, {a.get('duration_min')}min"
        for a in sorted(current or [], key=lambda a: a.get("date", ""))
        if start.isoformat() <= a.get("date", "") <= today.isoformat() and a not in planned
    ]


def _week_input(previous: list[dict], current: list[dict] | None, fetch_failed: bool) -> str:
    week_start, week_end = week_bounds(False)
    last_start = week_start - timedelta(days=7)
    last_end = week_start - timedelta(days=1)
    last_rows = _week_rows(last_start)
    planned = today_view._planned(last_rows)
    done = today_view._totals(previous, last_start, last_end)

    def amount(value) -> str:
        return "unknown" if value is None else f"{round(value, 1):g}"

    lines = [
        f"Last week ({last_start:%b %d} to {last_end:%b %d})",
        f"Planned: {amount(planned['km'])} km, {amount(planned['vert_m'])} m climbing",
        f"Done: {amount(done['km'])} km, {amount(done['vert_m'])} m climbing",
        "Key sessions:",
    ]
    keys = key_sessions(last_rows)
    for _, row in sorted(keys.items()):
        state = "done" if _done_activities(row, previous) else "missed"
        lines.append(f"- {state}: {_planned_line(row)}")
    if not keys:
        lines.append("- none planned")
    lines += ["", f"This week ({week_start:%b %d} to {week_end:%b %d})"]
    rows = _week_rows(week_start)
    today = athlete_today()
    earlier = [r for r in rows if r["date"] < today.isoformat()]
    ahead = [r for r in rows if r["date"] >= today.isoformat()]
    line = lambda r: _so_far_line(r, today, current, fetch_failed)
    if today > week_start:
        lines.append("Earlier this week")
        lines += [line(r) for r in earlier] or ["- nothing planned"]
        lines.append("Still ahead, from today")
    lines += [line(r) for r in ahead] or ["- nothing planned yet"]
    unplanned = _unplanned(rows, current, week_start, today)
    if unplanned:
        lines.append("Also recorded this week, not a planned session")
        lines += unplanned
    if rows and rows[0].get("phase"):
        lines.append(f"Phase: {rows[0]['phase']}")
    return "\n".join(lines)


_SESSION_TASK = """Write a check-in on the session below, comparing the plan with what was done.
- 2 to 4 short sentences, never more: on target or not, and the one thing that matters most (for example pace fading across reps, effort above the planned zone, climbing too hard).
- If all went to plan, say so in one sentence and nothing more.
- Judge pace and effort only from the lap data, never from whole-activity averages. If the data is totals per split type rather than single laps, claim nothing rep by rep.
- You may end with at most one question, such as how hard a rep felt (RPE)."""

_WEEK_TASK = """Write the brief for the start of a training week.
- 2 to 4 short sentences, never more: last week planned against done (km, climbing, key sessions hit or missed), then what this week holds and why.
- You may end with at most one question."""

_REST_OF_WEEK_TASK = """Write the brief for the rest of a training week that is already under way.
- 2 to 4 short sentences, never more: last week planned against done (km, climbing, key sessions hit or missed), then what is still ahead from today and why.
- Never call this the start of the week, and never describe an earlier day as still to come.
- You may end with at most one question."""


def _note_line(note: dict) -> str:
    """A coach note with the athlete's date it was written on."""
    written = datetime.fromisoformat(str(note["created_at"]))
    local = written.astimezone(ZoneInfo(get_athlete_timezone_name()))
    return f"- {local:%b %d %Y}: {note['content']}"


def _messages(kind: str, data: str) -> list[dict]:
    about = [f"- {r['content']}" for r in get_athlete_references("athlete_profile")]
    notes = [_note_line(n) for n in get_coach_notes(limit=5)]
    today = athlete_today()
    if kind != "week":
        task = _SESSION_TASK
    else:
        task = _WEEK_TASK if today == week_bounds(False)[0] else _REST_OF_WEEK_TASK
    system = "\n\n".join(filter(None, [
        "You are the athlete's trail-running coach. They read this on their phone.",
        chat_mod._methodology_block("coach"),
        task,
        f"Today is {today:%A %b %d %Y}.",
        "Plain text, no Markdown, no greeting, second person. Use only the data given and "
        "its dates.",
        "About the athlete:\n" + "\n".join(about) if about else "",
        "Coach notes, each with the date it was written. Older notes are background, "
        "not this week's news.\n" + "\n".join(notes) if notes else "",
        language.prompt_rule(),
    ]))
    return [{"role": "system", "content": system}, {"role": "user", "content": data}]


# ── The guards around the model call ─────────────────────────────────────────

def _claim(prefix: str, cap: int) -> str | None:
    """Take one of `cap` numbered rows; its key, or None when all are taken."""
    for n in range(1, cap + 1):
        key = f"{prefix}:{n}"
        if insert_config_blob(key, datetime.now(timezone.utc).isoformat()):
            return key
    return None


def _claim_slot() -> str | None:
    """Take one model call out of the caps. None if taken, else what to show."""
    day_key = _claim(f"checkin_day:{athlete_today().isoformat()}", DAY_CAP)
    if not day_key:
        return LIMIT_DAY
    if not _claim(f"checkin_week:{week_bounds(False)[0].isoformat()}", WEEK_CAP):
        delete_config_blob(day_key)
        return LIMIT_WEEK
    return None


def _lock(key: str) -> str | None:
    """Take the single generation lock; the value to release it with, or None."""
    value = json.dumps({"key": key, "owner": uuid.uuid4().hex, "at": time.time()})
    if insert_config_blob(_LOCK_KEY, value):
        return value
    held = get_config_blob(_LOCK_KEY)
    if held is not None and not _lock_holder(held) and replace_config_blob(_LOCK_KEY, held, value):
        return value  # its owner died
    return None


def _lock_holder(value: str | None) -> str | None:
    """The key being generated, unless the lock is free or stale."""
    try:
        lock = json.loads(value or "null")
        return lock["key"] if time.time() - lock["at"] < LOCK_STALE_S else None
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def _wait_for_other() -> None:
    if not _waiters.acquire(blocking=False):
        return
    try:
        until = time.monotonic() + WAIT_S
        while _lock_holder(get_config_blob(_LOCK_KEY)) and time.monotonic() < until:
            time.sleep(0.2)
    finally:
        _waiters.release()


def _call(kind: str, data: str, attempt: int) -> str:
    """One model call, logged like a chat turn: sizes and times, no text."""
    start = time.perf_counter()
    tokens, status, error = None, "error", None
    try:
        response = llm.completion(_messages(kind, data), None, max_tokens=_MAX_TOKENS,
                                  single_request=True, timeout=CALL_TIMEOUT_S)
        tokens = chat_metrics.token_usage(response)
        text = (response.choices[0].message.content or "").strip()
        if not text:
            raise ValueError("the model returned no text")
        status = "ok"
        return trim(text)
    except Exception as e:
        error = type(e).__name__
        raise
    finally:
        record = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind, "attempt": attempt, "status": status, "error_type": error,
            "model": llm.model_string(), "total_ms": round((time.perf_counter() - start) * 1000),
            **{f: (tokens or {}).get(f) for f in chat_metrics.TOKEN_FIELDS},
        }
        sys.stdout.write(f"checkin_metrics {json.dumps(record)}\n")
        sys.stdout.flush()


def _generate(item: dict, attempts: int, automatic: bool) -> str | None:
    """Make (or remake) `item`'s check-in. Returns the limit message if a cap
    stopped it."""
    held = _lock(item["key"])
    if not held:
        other = _lock_holder(get_config_blob(_LOCK_KEY))
        _wait_for_other()
        # This check-in was being made: show that one. Another was: now make this.
        held = None if other == item["key"] else _lock(item["key"])
        if not held:
            return None
    try:
        old = load(item["key"])
        if automatic and old:
            return None  # made while this request was on its way
        # Without fresh activities, a remake uses what the last one was written from.
        if item["kind"] == "week" and "previous" in item:
            data = _week_input(item["previous"], item["current"], item["fetch_failed"])
        elif item.get("activities"):
            data = _session_input(item["row"], item["activities"])
        else:
            data = (old or {}).get("context")
        record = {
            "kind": item["kind"], "date": item["date"],
            "made_on": (old or {}).get("made_on") or athlete_today().isoformat(),
            "text": (old or {}).get("text", ""), "context": (old or {}).get("context", ""),
        }
        if not data:
            # No call was made: an automatic run stores nothing and tries again
            # on the next load, when the laps may be there.
            if not automatic:
                _save(item["key"], {**record, "failed": True})
            return None
        for attempt in range(1, attempts + 1):
            limit = _claim_slot()
            if limit:
                logging.warning("check-in not made, %s (%s)", limit, item["key"])
                return limit
            _save(item["key"], {**record, "failed": True})
            try:
                text = _call(item["kind"], data, attempt)
            except Exception as e:
                logging.warning("check-in attempt %d failed: %s", attempt, type(e).__name__)
                continue
            _save(item["key"], {**record, "text": text, "context": data, "failed": False})
            return None
        return None
    finally:
        delete_config_blob(_LOCK_KEY, held)


def _used(prefix: str, cap: int) -> int:
    return sum(get_config_blob(f"{prefix}:{n}") is not None for n in range(1, cap + 1))


def calls_left() -> int:
    """Model calls the caps still allow today."""
    day = _used(f"checkin_day:{athlete_today().isoformat()}", DAY_CAP)
    week = _used(f"checkin_week:{week_bounds(False)[0].isoformat()}", WEEK_CAP)
    return max(0, min(DAY_CAP - day, WEEK_CAP - week))


# ── What Today shows ─────────────────────────────────────────────────────────

def _view(item: dict, limit: str | None = None) -> dict | None:
    record = load(item["key"])
    text = (record or {}).get("text", "")
    notice = limit
    if _lock_holder(get_config_blob(_LOCK_KEY)) == item["key"]:
        state = "pending"
    elif text:
        state = "ready"
        if not notice and record.get("failed"):
            notice = FAILED
    elif limit:
        state = "limit"
    elif record:
        state = "error"
    elif "previous" in item or item.get("activities"):
        state = "due" if mode() == "auto" else "offer"
    else:
        return None
    return {"kind": item["kind"], "key": item["key"], "date": item["date"], "state": state,
            "text": text, "notice": notice, "rewrites_left": calls_left(), "day_cap": DAY_CAP}


def _refreshed(item: dict, current, previous, fetch_failed: bool) -> dict:
    """A stored item with its plan and activities read again, when they can
    still be found (otherwise the stored input is used)."""
    if item["kind"] == "week":
        if previous is None:
            return item
        return {**item, "previous": previous, "current": current, "fetch_failed": fetch_failed}
    row, this_week = _session_row(date.fromisoformat(item["date"]))
    acts = _done_activities(row, current if this_week else previous) if row else []
    return {**item, "row": row, "activities": acts} if acts else item


def _shown_item(key: str, current, previous, fetch_failed: bool) -> dict | None:
    """The check-in under `key`, which is no longer the due one, if the tile can
    still be showing it: this week's brief, or today's or yesterday's session."""
    week = week_bounds(False)[0].isoformat()
    if key == _key("week", week):
        item = {"kind": "week", "key": key, "date": week, "record": load(key)}
        if not item["record"]:
            if previous is None:
                return None
            item.update(previous=previous, current=current, fetch_failed=fetch_failed)
        return item
    today = athlete_today()
    for day in (today, today - timedelta(days=1)):
        if key == _key("session", day.isoformat()):
            return _session_item(day, current, previous, fetch_failed)
    return None


def run(action: str | None, current: list[dict] | None, previous: list[dict] | None,
        fetch_failed: bool = False, key: str | None = None) -> dict | None:
    """Today's check-in. `action`: None only reads; "auto" (a Today load) makes
    a due one in Auto mode; "generate" (a button) makes or remakes the one
    under `key`, the check-in on screen."""
    setting = mode()
    if setting == "off":
        return None
    item = due(current, previous, fetch_failed)
    if action == "generate" and key and (not item or item["key"] != key):
        # What is due has moved on since the tile was drawn: the press is still for
        # what it shows. An older key makes no call.
        shown = _shown_item(key, current, previous, fetch_failed)
        if shown:
            item = shown
        else:
            action = None
    if not item:
        return None
    limit = None
    if action and _lock_holder(get_config_blob(_LOCK_KEY)) == item["key"]:
        _wait_for_other()  # another request is writing it: answer with the result
    elif action == "generate":
        # A button press is one call.
        # Without laps a session check-in is rewritten from its stored input.
        if item["record"] and not (fetch_failed and item["kind"] == "session"):
            item = _refreshed(item, current, previous, fetch_failed)
        limit = _generate(item, attempts=1, automatic=False)
    elif action == "auto" and setting == "auto" and not item["record"]:
        limit = _generate(item, attempts=AUTO_ATTEMPTS, automatic=True)
    view = _view(item, limit)
    if action and view and view["state"] == "due":
        # Nothing was made. Say so, rather than leave the tile "writing": either
        # another check-in holds the lock or there was no lap data to write from.
        view["state"] = "pending" if _lock_holder(get_config_blob(_LOCK_KEY)) else "error"
    return view


# ── Talking it over in Chat ──────────────────────────────────────────────────

_SEED_PREFIX = "chat_seed:"


def seed_chat(session_id: str, record: dict) -> None:
    what = "weekly brief" if record["kind"] == "week" else "check-in"
    set_config_blob(
        _SEED_PREFIX + session_id,
        f"## This chat follows your {what} of {_day_label(record['made_on'])}\n"
        f"The first message of this chat is what you wrote. You wrote it from:\n\n{record['context']}")


def open_chat(key: str, create) -> str | None:
    """The id of the chat for the check-in under `key`: the one it opened before
    while that still exists, else `create(session_id, record)` makes one.
    None without a check-in."""
    for _ in range(3):  # two presses at once must end in one chat
        record = load(key)
        if not record or not record.get("text"):
            return None
        old = get_config_blob(key)
        record = json.loads(old)
        if record.get("chat_id") and get_session(record["chat_id"]):
            return record["chat_id"]
        session_id = uuid.uuid4().hex
        seed_chat(session_id, record)
        create(session_id, record)
        if replace_config_blob(key, old, json.dumps({**record, "chat_id": session_id})):
            return session_id
        delete_session(session_id)
        forget_chat(session_id)
    raise RuntimeError("the check-in kept changing")


def chat_seed(session_id) -> str | None:
    return get_config_blob(_SEED_PREFIX + session_id) if isinstance(session_id, str) else None


def forget_chat(session_id: str) -> None:
    delete_config_blob(_SEED_PREFIX + session_id)


def add_to_chat(seed: str, context: str, messages: list[dict]) -> tuple[str, list[dict]]:
    """The context and messages of a turn in a chat that began with a check-in.
    Providers expect a user message first, so the request for it is added."""
    stable, changing = chat_mod.split_context(context)
    context = "\n\n".join(filter(None, [changing, seed, stable]))
    if messages and messages[0].get("role") == "assistant":
        messages = [{"role": "user", "content": "Give me your check-in."}] + messages
    return context, messages
