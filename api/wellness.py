"""Overnight recovery data: parsing, storage sync, and the "your normal" bands.

Ported from ultra-coach (`ingestion/garmin_personal_wellness.py` for the response
shapes, `dashboard.py` for the bands and traffic light).

Display only. The Today tab is the only reader: planning and the coach's context
do not use this data (that is a separate decision).

A missing or non-numeric field yields no reading, never a guess.
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import statistics
import threading
import time
from datetime import date, timedelta
from typing import Any

from api import garmin_errors, garmin_personal
from api.db import (
    delete_demo_wellness, get_config_blob, set_config_blob, upsert_wellness,
)

BASELINE_NIGHTS = 28      # the athlete's "normal" is the 4 weeks before last night
MIN_BASELINE_NIGHTS = 14  # fewer is too thin to call anything unusual
GRAPH_NIGHTS = 28
BACKFILL_DAYS = 28
RANGE_DAYS = 28           # days per request (checked against a real account)
RESYNC_DAYS = 2           # late syncs and revisions of recent nights
WATCH_SD = 1.0            # SDs to the worse side: beyond this is "watch"
OFF_SD = 2.0              # ...and beyond this is "off"

# metric -> display rules. HRV (RMSSD) is right-skewed, so its band is on ln().
METRICS = {
    "sleep_duration": {"unit": "s",     "log": False, "higher_is_worse": False},
    "sleep_score":    {"unit": "score", "log": False, "higher_is_worse": False},
    "hrv_rmssd":      {"unit": "ms",    "log": True,  "higher_is_worse": False},
    "resting_hr":     {"unit": "bpm",   "log": False, "higher_is_worse": True},
}
# Garmin judges HRV against its own multi-week baseline, so its label sets the light.
HRV_STATUS_RATING = {"BALANCED": "normal", "UNBALANCED": "watch", "LOW": "off", "POOR": "off"}

_STATE_KEY = "wellness_sync"
_sync_lock = threading.Lock()


# ── Parsing ─────────────────────────────────────────────────────────────────

def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _records(payload: Any, key: str | None = None) -> list[dict]:
    if key is not None:
        payload = payload.get(key) if isinstance(payload, dict) else None
    return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []


def _night_of(record: dict) -> str | None:
    day = record.get("calendarDate")
    try:
        return date.fromisoformat(day).isoformat()
    except (TypeError, ValueError):
        return None


def parse_personal_api_wellness(sleep: Any, hrv: Any, daily: Any) -> list[dict]:
    """One range's three responses -> rows of {night, metric, value, value_text}."""
    rows: list[dict] = []

    def add(night, metric, value=None, value_text=None):
        rows.append({"night": night, "metric": metric, "value": value, "value_text": value_text})

    for record in _records(sleep):
        night = _night_of(record)
        if not night:
            continue
        asleep = _number(record.get("sleepTimeSeconds"))
        if asleep is not None and asleep > 0:
            add(night, "sleep_duration", asleep)
        scores = record.get("sleepScores")
        overall = scores.get("overall") if isinstance(scores, dict) else None
        score = _number(overall.get("value")) if isinstance(overall, dict) else None
        if score is not None:
            add(night, "sleep_score", score)

    for record in _records(hrv, "hrvSummaries"):
        night = _night_of(record)
        if not night:
            continue
        rmssd = _number(record.get("lastNightAvg"))
        if rmssd is not None and rmssd > 0:
            add(night, "hrv_rmssd", rmssd)
        status = record.get("status")
        if isinstance(status, str) and status:
            add(night, "hrv_status", value_text=status)

    for record in _records(daily, "data"):
        night = _night_of(record)
        heart_rate = record.get("heartRate")
        resting = _number(heart_rate.get("restingValue")) if isinstance(heart_rate, dict) else None
        if night and resting is not None and resting > 0:
            add(night, "resting_hr", resting)

    return rows


# ── Bands and traffic light ─────────────────────────────────────────────────

def normal_band(values: list[float], log_scale: bool = False) -> dict | None:
    """Mean ± 1 population SD (on ln(value) when log_scale, converted back)."""
    if log_scale:
        values = [v for v in values if v > 0]
    if len(values) < MIN_BASELINE_NIGHTS:
        return None
    xs = [math.log(v) for v in values] if log_scale else values
    mean, sd = statistics.fmean(xs), statistics.pstdev(xs)
    back = math.exp if log_scale else (lambda x: x)
    return {"mean": round(back(mean), 1), "low": round(back(mean - sd), 1),
            "high": round(back(mean + sd), 1)}


def rating(value: float | None, baseline: list[float], higher_is_worse: bool,
           log_scale: bool = False) -> str | None:
    """"normal" | "watch" | "off", counting only the side that is worse."""
    if log_scale:
        baseline = [v for v in baseline if v > 0]
        if value is not None and value <= 0:
            return None
    if value is None or len(baseline) < MIN_BASELINE_NIGHTS:
        return None
    xs = [math.log(v) for v in baseline] if log_scale else baseline
    x = math.log(value) if log_scale else value
    mean, sd = statistics.fmean(xs), statistics.pstdev(xs)
    worse_by = (x - mean) if higher_is_worse else (mean - x)
    if worse_by <= 1e-9:
        return "normal"
    if sd <= 1e-9:
        return "off"
    z = worse_by / sd
    return "off" if z > OFF_SD else "watch" if z > WATCH_SD else "normal"


def recovery_view(rows: list[dict], today: date) -> dict:
    """Last night (strictly `today`) against the BASELINE_NIGHTS before it."""
    night = today.isoformat()
    since = (today - timedelta(days=BASELINE_NIGHTS)).isoformat()
    graph_since = (today - timedelta(days=GRAPH_NIGHTS - 1)).isoformat()
    by_metric: dict[str, dict] = {}
    for r in rows:
        if since <= r["night"] <= night:
            stored = r["value_text"] if r["metric"] == "hrv_status" else r["value"]
            if stored is not None:
                by_metric.setdefault(r["metric"], {})[r["night"]] = stored

    metrics = {}
    for name, rule in METRICS.items():
        nights = by_metric.get(name, {})
        baseline = [v for d, v in sorted(nights.items()) if d < night]
        value = nights.get(night)
        metrics[name] = {
            "value": value,
            "unit": rule["unit"],
            "normal": normal_band(baseline, rule["log"]),
            "rating": rating(value, baseline, rule["higher_is_worse"], rule["log"]),
            "baseline_nights": len(baseline),
            "series": [{"date": d, "value": v} for d, v in sorted(nights.items()) if d >= graph_since],
        }

    status = str(by_metric.get("hrv_status", {}).get(night, "")).upper()
    known = status if status in HRV_STATUS_RATING else None
    metrics["hrv_rmssd"]["status"] = known
    if known and metrics["hrv_rmssd"]["value"] is not None:
        metrics["hrv_rmssd"]["rating"] = HRV_STATUS_RATING[known]
    return {"night": night, "min_baseline_nights": MIN_BASELINE_NIGHTS, "metrics": metrics}


# ── Sync ────────────────────────────────────────────────────────────────────

def sync_state() -> dict:
    try:
        state = json.loads(get_config_blob(_STATE_KEY) or "{}")
        return state if isinstance(state, dict) else {}
    except ValueError:
        return {}


def sync(today: date, max_age_s: int = 0) -> None:
    """Pull wellness from Garmin unless the last attempt is younger than max_age_s
    (after a failed attempt, the shorter retry backoff).

    The first run backfills BACKFILL_DAYS. `through` only advances when every
    request succeeded, so a failed range is asked for again next time."""
    if not garmin_personal.garmin_personal_configured():
        return
    with _sync_lock:
        state = sync_state()
        fails = state.get("fails", 0)
        if fails:
            max_age_s = garmin_errors.retry_delay(fails, max_age_s)
        if time.time() - state.get("at", 0) < max_age_s:
            return
        start = today - timedelta(days=BACKFILL_DAYS)
        through = state.get("through")
        if through:
            start = max(start, min(date.fromisoformat(through), today) - timedelta(days=RESYNC_DAYS))

        rows: list[dict] = []
        missing: list[str] = []
        error = None
        chunk = start
        while chunk <= today:
            end = min(chunk + timedelta(days=RANGE_DAYS - 1), today)
            got = garmin_personal.fetch_wellness(chunk, end)
            rows += parse_personal_api_wellness(got["sleep"], got["hrv"], got["daily"])
            missing += [m for m in got["missing"] if m not in missing]
            error = got["error"] or error
            chunk = end + timedelta(days=1)

        delete_demo_wellness()  # demo nights must never sit in a real baseline
        upsert_wellness(rows, "garmin")
        if not missing and not error:
            through = today.isoformat()
        logging.info("wellness sync %s – %s: %d readings, missing=%s error=%s",
                     start, today, len(rows), missing, error)
        set_config_blob(_STATE_KEY, json.dumps(
            {"at": time.time(), "through": through, "missing": missing, "error": error,
             "fails": fails + 1 if error else 0}))


# ── Demo data ───────────────────────────────────────────────────────────────

def demo_enabled() -> bool:
    return (os.environ.get("SEED_DEMO_DATA", "").strip().lower() in ("1", "true", "yes", "on")
            and not garmin_personal.garmin_personal_configured())


def seed_demo(today: date) -> None:
    """Made-up nights up to `today` (same values for the same date)."""
    rows = []
    for back in range(BASELINE_NIGHTS, -1, -1):
        day = today - timedelta(days=back)
        rnd = random.Random(day.toordinal())
        night = day.isoformat()
        for metric, value in (
            ("sleep_duration", round(rnd.gauss(26400, 2200))),
            ("sleep_score", max(30, min(98, round(rnd.gauss(79, 7))))),
            ("hrv_rmssd", round(rnd.gauss(62, 6))),
            ("resting_hr", round(rnd.gauss(48, 1.8))),
        ):
            rows.append({"night": night, "metric": metric, "value": value, "value_text": None})
        rows.append({"night": night, "metric": "hrv_status", "value": None, "value_text": "BALANCED"})
    upsert_wellness(rows, "demo")
