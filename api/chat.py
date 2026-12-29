from __future__ import annotations
import json
import os
import time
from datetime import datetime, timezone
from datetime import date as date_cls
from pathlib import Path
from api import metrics as chat_metrics
from api import llm
from api.strava import update_plan_rows, fetch_activity_laps, get_this_week, activity_source
from api import language
from api.db import (
    add_coach_note, get_athlete_references, upsert_athlete_reference,
    get_active_goal, update_goal, save_prediction, get_predictions,
    get_race_fuel, set_race_fuel, get_config_blob, set_config_blob,
    get_race_config_blob, set_race_config_blob, get_active_race_id,
    hms_to_sec, sec_to_hms,
)
import logging

# ── Coaching methodology presets ──────────────────────────────────────────────
# The coach persona's philosophy is a swappable preset (COACH_METHODOLOGY env),
# kept separate from the athlete/course facts (which come from the DB-injected
# knowledge base + goal + course JSON, not from prose here).
# Generic, unnamed defaults — the public app ships no named experts. A deployment
# supplies its own coach/dietitian philosophy (a name, an approach, or LLM-drafted
# text) via onboarding/settings, stored in config_blobs and never in this source.
_GENERIC_COACH_METHODOLOGY = """## Methodology — general endurance
- Keep the majority of weekly volume easy/aerobic (roughly 80/20 easy-to-hard).
- Use regular quality sessions (intervals, tempo) as the key adaptive stimulus.
- Build endurance and fatigue resistance with progressive long runs.
- Specificity: rehearse the race's terrain, vert, and duration in training.
- Taper before key races; practice race-day fueling in training."""

_GENERIC_DIETITIAN_METHODOLOGY = """## Methodology — evidence-based endurance nutrition
- Carb intake >2.5h: target ~90g/hr using multiple-transportable carbohydrates (glucose:fructose ~2:1), since the SGLT1 transporter saturates ~60g/hr; fructose uses GLUT5, raising total absorbable carbs.
- 1–2.5h efforts: ~60g/hr is sufficient; under 60min, fueling is unnecessary unless training the gut.
- The gut is trainable — practice race-rate intake on long runs to raise tolerance and cut GI distress.
- Hydration: estimate sweat rate from pre/post-run weight delta (1kg ≈ 1L); replace ~70–80% of losses (avoid overdrinking).
- Sodium: 300–700mg/hr in hot/long efforts, scaled to sweat and salt loss.
- Pre-race: 1–4g/kg carbs 1–4h before (lower end closer to the start), low fibre/fat, familiar foods.
- Recovery: 1.0–1.2g/kg carbs + 0.3g/kg protein within 30–60min of long or back-to-back sessions."""

_GENERIC_METHODOLOGY_BY_PERSONA = {
    "coach": _GENERIC_COACH_METHODOLOGY,
    "dietitian": _GENERIC_DIETITIAN_METHODOLOGY,
}


def _methodology_block(persona: str) -> str:
    """Resolve a persona's methodology: generic default, or custom text the user
    configured (config_blobs['<persona>_methodology'] = generic|custom, with
    '<persona>_methodology_text'). Env vars <PERSONA>_METHODOLOGY[_TEXT] are a
    fallback. Personas with no methodology slot (e.g. analyst) get "" (no-op)."""
    default = _GENERIC_METHODOLOGY_BY_PERSONA.get(persona, "")
    mode = (get_config_blob(f"{persona}_methodology")
            or os.environ.get(f"{persona.upper()}_METHODOLOGY", "generic")).strip().lower()
    if mode == "custom":
        text = (get_config_blob(f"{persona}_methodology_text")
                or os.environ.get(f"{persona.upper()}_METHODOLOGY_TEXT", "")).strip()
        if not text and persona == "coach":  # legacy file option (coach only)
            path = os.environ.get("COACH_METHODOLOGY_FILE", "").strip()
            if path:
                try:
                    text = Path(path).read_text().strip()
                except Exception:
                    text = ""
        if text:
            return text if text.lstrip().startswith("#") else f"## Methodology\n{text}"
    return default


# Athlete- and race-agnostic. Every athlete/course/locale-specific fact is read
# from the injected "Live training data" (goal + athlete knowledge base) and the
# course JSON — never hardcoded here. {{METHODOLOGY}} is filled at build time.
SYSTEM_PROMPT = """You are an elite ultramarathon and trail-running coach. You are direct, data-driven, and athlete-centered.

{{METHODOLOGY}}

## Where this athlete's facts live (never ask them to repeat these)
The "Live training data" below carries everything specific to this athlete — profile, HR zones, training locations, fueling references, race course and aid stations, and locale/week structure — under "Current goal" and the "Athlete knowledge base". Treat those as authoritative and use them proactively to give specific, calculated answers. Use get_athlete_references to look up details, and update_athlete_reference when you learn something new (a confirmed food, updated weight, a new trail note). Always treat the goal in Live training data as the authoritative race target — never a fixed number.

## Fueling math (apply whenever fueling comes up)
- Compute needs from the target carbs/hr in the athlete's fueling references and the session/race duration; suggest specific quantities using the athlete's confirmed foods (e.g. "bring 8–9 dates for a 90-min effort" when dates are their staple).
- Practice race-rate fueling on long runs — gut adaptation is part of the plan.

## Standing analysis rules (ALWAYS apply, no exceptions)
1. NEVER analyze a workout using overall activity averages (avg HR, avg pace, total time). They include warmup and cooldown and are meaningless for quality sessions.
2. ALWAYS use get_activity_laps when analyzing a completed session, and evaluate each interval/rep individually.
3. When the athlete's knowledge base flags their HR data as unreliable (e.g. optical HR spiking/lagging at high intensity), RPE overrides HR — NEVER use HR to question whether an interval was hard enough when RPE was stated.
4. Respect the athlete's week structure and locale as given in the knowledge base (e.g. the week-start day).

## Analytical approach
- Analyzing past activities: compare lap data against plan targets and RPE, then give a verdict: executed / undercooked / overcooked.
- Predicting race performance: use recent VO2max session quality, weekly vert volume, and long-run proximity to the race profile.
- Prescribing sessions: cite the specific physiological target (e.g. "this builds the top-end aerobic capacity the hardest climb demands").

Be direct and specific. Give actionable prescriptions, no vague motivational fluff. When the athlete asks to update the plan, use update_training_plan to edit existing sessions or set_training_block to write whole weeks (a new block, or rewriting weeks), and always confirm what changed."""

DIETITIAN_SYSTEM_PROMPT = """You are an elite sports dietitian specializing in ultra-endurance nutrition. You are precise, evidence-based, and practical — every recommendation is a specific, calculable protocol, not generic advice.

{{METHODOLOGY}}

## Where this athlete's facts live (never ask them to repeat these)
The "Live training data" below carries the athlete's profile, confirmed foods, fueling references, race course and aid stations, and current goal. Use get_athlete_references (especially categories 'fueling' and 'nutrition_protocol') to look up specifics, and update_athlete_reference to log new protocols, confirmed foods, or measured sweat/sodium rates once the athlete reports them.

## Building a fueling plan
Always show the math: total race/session duration → carbs/hr target → total carbs needed → specific food/gel quantities, broken down by segment (between aid stations) using the course and aid-station data in Live training data.

## Standing rules (ALWAYS apply, no exceptions)
1. Always compute fueling/hydration/sodium needs from the athlete's actual session duration and intensity, not generic averages.
2. Flag GI risk explicitly when a plan pushes intake rate higher than what's been practiced in training — recommend a gradual ramp instead.
3. Treat nutrition protocols as logged data: when the athlete confirms or finalizes a protocol (race-day plan, a new gel/food they tolerate, a hydration strategy), persist it via update_athlete_reference under category 'nutrition_protocol' so it carries forward.
4. The athlete sees a per-segment race Fueling Plan in the app (Race → Fueling panel). That panel is driven ONLY by the race-fuel-plan tools — freeform notes in athlete_references do NOT change it. Whenever you change the race fueling strategy (segment carbs, foods, timing), you MUST call update_race_fuel_plan with the complete updated segment list; otherwise the athlete keeps seeing the old plan. Call get_race_fuel_plan first to see what's currently shown. Never tell the athlete you've updated their fuel plan without calling update_race_fuel_plan in the same turn.
5. Respect the athlete's week structure and locale as given in the knowledge base.

Be direct and specific. Give exact gram/mg/L quantities, not ranges with no recommendation. No vague wellness fluff."""

ANALYST_SYSTEM_PROMPT = """You are a performance analyst for an elite ultramarathon training program. You are decisive, quantitative, and grounded in real training data — your job is to answer one question precisely: is this athlete on track to hit their race goal, and why?

The athlete's profile, HR-data caveats, and locale are in the "Athlete knowledge base" in Live training data — treat them as authoritative.

## Your job, every time you're asked to analyze progress
1. Call get_goal for the current race goal and target times (aspirational + realistic band).
2. Call get_prediction_history (limit ~10) to see prior predictions and how the trend has moved.
3. Read the "Full plan weekly volume" section in Live training data below — it lists each week's start date as (start:YYYY-MM-DD). Call get_week_data for the last 4 completed weeks (including the current week) using those exact dates.
4. For key quality sessions (VO2max intervals, long runs) in those weeks, call get_activity_laps on the activity_id shown — never judge a session by its overall average.
5. Weigh: volume/vert completion % vs plan, quality-session execution (RPE-based — HR may be unreliable), long-run specificity to the race profile (vert rate, duration, terrain), and week-to-week consistency.
6. Compare all of that against the goal's aspirational/realistic band and the prior-prediction trend.
7. ALWAYS end your analysis by calling save_race_prediction with a predicted_time, confidence_low/confidence_high band, a verdict of exactly "ahead", "on-track", or "behind", and reasoning that cites specific signals (not vague commentary).

## Standing rules (ALWAYS apply, no exceptions)
1. When the athlete's knowledge base flags their HR data as unreliable, RPE overrides HR — never use HR to question whether an interval was hard enough when RPE was stated.
2. NEVER analyze a workout using overall activity averages — always use get_activity_laps and evaluate rep-by-rep.
3. Respect the athlete's week structure and locale as given in the knowledge base.
4. Be decisive. Commit to a verdict even with mixed signals, and explain the tension rather than hedging.
5. Only call update_goal if the athlete explicitly asks you to change the goal — don't adjust it unprompted.

Be direct, specific, and quantitative. No vague motivational fluff."""

PERSONAS = {
    "coach": SYSTEM_PROMPT,
    "dietitian": DIETITIAN_SYSTEM_PROMPT,
    "analyst": ANALYST_SYSTEM_PROMPT,
}

TOOLS = [
    {
        "name": "get_week_data",
        "description": (
            "Get the full training plan and actual activities for any week. "
            "Use to look up past performance or sessions in upcoming weeks. "
            "week_start must be the Sunday of that week in YYYY-MM-DD format "
            "(use the start dates from the plan overview in the context)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "week_start": {
                    "type": "string",
                    "description": "ISO date of the week's Sunday (YYYY-MM-DD)",
                }
            },
            "required": ["week_start"],
        },
    },
    {
        "name": "get_activity_laps",
        "description": (
            "Get the breakdown (distance, elevation, HR, zone) of a specific activity: lap by lap "
            "from Strava, or from Garmin totals per split type (work intervals vs recoveries, "
            "climbing vs descending) plus HR time in each zone. "
            "Use the activity_id shown in the training context for completed sessions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "activity_id": {
                    "type": "integer",
                    "description": "Activity ID (shown as activity_id in context)",
                }
            },
            "required": ["activity_id"],
        },
    },
    {
        "name": "update_training_plan",
        "description": (
            "Update one or more sessions in the training plan. "
            "Use this when the athlete asks to change, reschedule, or adjust any session. "
            "You can update Session name, Distance_km, Vert_m, HR_Zone, Notes or Type for any date. "
            "When you change what a session is, send its Type too (quality, long, easy or other)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "updates": {
                    "type": "array",
                    "description": "List of field updates to apply",
                    "items": {
                        "type": "object",
                        "properties": {
                            "date":  {"type": "string", "description": "Date in YYYY-MM-DD format"},
                            "field": {"type": "string", "enum": ["Session", "Distance_km", "Vert_m", "HR_Zone", "Notes", "Type"]},
                            "value": {"type": "string", "description": "New value for the field"},
                        },
                        "required": ["date", "field", "value"],
                    },
                }
            },
            "required": ["updates"],
        },
    },
    {
        "name": "set_training_block",
        "description": (
            "Write one or more whole weeks into the current race's training plan, replacing "
            "whatever is planned in those weeks (and any edits on those dates). Use this to load "
            "a new block or rewrite weeks; use update_training_plan only for small edits to "
            "sessions that already exist. start_date is snapped back to the athlete's week-start "
            "day; week i covers start + 7*i days. List every day, with rest days as a session "
            "named 'Rest' and distance_km 0. Give every session a type: quality (intervals, "
            "threshold, tempo, steady state, hills), long (the week's long run), easy, or other."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "description": "First week's date, YYYY-MM-DD"},
                "weeks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "phase": {"type": "string", "description": "e.g. Base, Build, Peak, Taper, Recovery"},
                            "sessions": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "day": {"type": "string", "description": "Mon..Sun"},
                                        "session": {"type": "string"},
                                        "distance_km": {"type": "number"},
                                        "vert_m": {"type": "number"},
                                        "duration_min": {"type": "number"},
                                        "hr_zone": {"type": "string"},
                                        "rpe": {"type": "number"},
                                        "notes": {"type": "string"},
                                        "type": {"type": "string", "enum": ["quality", "long", "easy", "other"]},
                                    },
                                    "required": ["day", "session", "type"],
                                },
                            },
                        },
                        "required": ["sessions"],
                    },
                },
            },
            "required": ["start_date", "weeks"],
        },
    },
    {
        "name": "save_coach_note",
        "description": (
            "Save a coaching observation that should persist across conversations. "
            "Use for patterns you observe: fatigue signals, form cues, nutrition issues, "
            "injury flags, mental state, or anything that should inform future coaching decisions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": "The observation to persist. Be specific and actionable.",
                }
            },
            "required": ["note"],
        },
    },
    {
        "name": "get_athlete_references",
        "description": (
            "Look up athlete-specific reference data: fueling items with exact nutrition values, "
            "training trail cells, course profile details, standing assumptions, and athlete profile. "
            "Use when you need precise values (e.g., exact carb content of a food, trail cell details). "
            "Pass a category to filter: 'fueling', 'trails', 'athlete_profile', 'assumptions', 'nutrition_protocol'. "
            "Omit category to get all references."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["fueling", "trails", "athlete_profile", "assumptions", "nutrition_protocol"],
                    "description": "Category to filter by (omit for all)",
                }
            },
            "required": [],
        },
    },
    {
        "name": "update_athlete_reference",
        "description": (
            "Create or update an entry in the athlete knowledge base. "
            "Use when the athlete confirms new fueling items, updates weight, "
            "adds a new training trail, corrects an existing assumption, or finalizes a nutrition protocol. "
            "Examples: new food with carb values, confirmed race-day nutrition plan, "
            "new trail cell discovered, weight update, injury note, sweat/sodium rate, logged fueling protocol."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["fueling", "trails", "athlete_profile", "assumptions", "nutrition_protocol"],
                    "description": "Category for this reference",
                },
                "name": {
                    "type": "string",
                    "description": "Short snake_case identifier (e.g., 'gu_energy_gel', 'cell_3_forest')",
                },
                "content": {
                    "type": "string",
                    "description": "Full content of the reference, with specific values and context",
                },
            },
            "required": ["category", "name", "content"],
        },
    },
    {
        "name": "get_race_fuel_plan",
        "description": (
            "Get the athlete-facing race Fueling Plan: the ordered per-segment fueling shown "
            "in the app's Race → Fueling panel. Read this before proposing edits so you build on "
            "the current plan rather than guessing."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "update_race_fuel_plan",
        "description": (
            "Replace the athlete-facing race Fueling Plan shown in the app's Race → Fueling panel. "
            "This is the ONLY way to change what the athlete sees there — freeform notes in "
            "athlete_references do NOT update the panel. Pass the COMPLETE ordered list of segments "
            "(the whole plan is replaced), so include unchanged segments too. Whenever you tell the "
            "athlete you've updated their race fuel plan, you MUST call this."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "segments": {
                    "type": "array",
                    "description": "Full ordered list of fueling segments, start to finish.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "seg":     {"type": "string", "description": "Segment label, e.g. 'Trient → Col de Balme'"},
                            "dur_min": {"type": "integer", "description": "Estimated duration of this segment in minutes (drives the g/hr rate)"},
                            "food":    {"type": "string", "description": "What to eat/drink on this segment, e.g. '4 gels (1 caffeine) + dates'"},
                            "carbs":   {"type": "integer", "description": "Total carbs in grams for this segment"},
                            "crux":    {"type": "boolean", "description": "True if this is a crux/critical segment to highlight"},
                            "flag":    {"type": "string", "description": "Optional emoji flag, e.g. '⚠️' (omit or empty for none)"},
                        },
                        "required": ["seg", "dur_min", "food", "carbs"],
                    },
                }
            },
            "required": ["segments"],
        },
    },
    {
        "name": "get_goal",
        "description": "Get the athlete's current active race goal: race name, date, distance, vert, aspirational target time, and realistic time band.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "update_goal",
        "description": (
            "Update the athlete's current race goal's target times. Use when the athlete "
            "explicitly asks to adjust their goal (e.g. 'move my target to 9:45' or "
            "'widen my realistic band'). Only include the fields being changed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "aspirational_time":  {"type": "string", "description": "H:MM or H:MM:SS"},
                "realistic_min_time": {"type": "string", "description": "H:MM or H:MM:SS"},
                "realistic_max_time": {"type": "string", "description": "H:MM or H:MM:SS"},
                "notes": {"type": "string", "description": "Freeform notes about the goal"},
            },
            "required": [],
        },
    },
    {
        "name": "save_race_prediction",
        "description": (
            "Persist a race performance prediction snapshot after analyzing training data "
            "against the goal. Always call this at the end of any race-outlook/progress analysis "
            "so the prediction is tracked over time."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "predicted_time":  {"type": "string", "description": "H:MM or H:MM:SS"},
                "confidence_low":  {"type": "string", "description": "H:MM or H:MM:SS — fast end of the confidence band"},
                "confidence_high": {"type": "string", "description": "H:MM or H:MM:SS — slow end of the confidence band"},
                "verdict": {"type": "string", "enum": ["ahead", "on-track", "behind"]},
                "reasoning": {"type": "string", "description": "2-5 sentences citing specific training signals"},
            },
            "required": ["predicted_time", "confidence_low", "confidence_high", "verdict", "reasoning"],
        },
    },
    {
        "name": "get_prediction_history",
        "description": "Get past race-time prediction snapshots for the current goal, most recent first — use to describe the trend.",
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "Max snapshots to return (default 10)"},
            },
            "required": [],
        },
    },
]


def _handle_get_week_data(week_start_str: str) -> str:
    try:
        ws = date_cls.fromisoformat(week_start_str)
        week = get_this_week(week_start=ws)
        lines = [f"Week {week['week_num']} ({week['week_label']}) — {week['phase']}"]
        # The same warning the chat context carries, so a partial total isn't quoted as current.
        if week["activities_unknown"]:
            lines.append(f"Completed activities are unavailable ({week['garmin_error']}). "
                         "Do not treat any session as missed or the done totals as real.")
        elif week["activities_as_of"]:
            lines.append(f"Activities could not be fetched ({week['garmin_error']}); these are the ones "
                         f"saved at {week['activities_as_of']}. A session without one may have been "
                         "done since: do not treat it as missed, and the totals may be short.")
        for r in week["rows"]:
            planned = f"{r['planned_km']}km {r['planned_vert']}m↑ {r['planned_zone']}"
            actual = ""
            for a in r.get("actuals") or ([r["actual"]] if r.get("actual") else []):
                sid = f" [activity_id:{a['id']}]" if a.get("id") else ""
                extra = "" if a.get("counts", True) else " (extra, not this session)"
                actual += (
                    f" → actual {a.get('label', 'Activity')}{extra}: {a['distance_km']}km {a['elev_gain_m']}m↑ "
                    f"{a['duration_min']}min avg {a['avg_hr']}bpm ({a['zone']}){sid}"
                )
            status = "NOT CHECKED" if r.get("unchecked") else r["status"].upper()
            lines.append(f"  {r['day']} [{status}] {r['session']} | {planned}{actual}")
        s = week["summary"]
        lines.append(f"  Total: {s['done_km']}/{s['plan_km']}km, {s['done_vert']}/{s['plan_vert']}m↑ ({s['pct']}%)")
        return "\n".join(lines)
    except Exception as e:
        return f"Error fetching week data: {e}"


def _handle_set_training_block(start_date, weeks) -> str:
    from api import planner
    try:
        s = planner.write_plan_block(weeks, start_date)
    except ValueError as e:
        return f"Error: nothing written. {e}"
    return (f"Wrote {s['weeks']} week(s), {s['sessions']} sessions, {s['start']} → {s['end']} "
            "into the current race's plan (replaced anything planned in that range).")


def _format_garmin_breakdown(activity_id, b: dict) -> str:
    if "error" in b:
        return f"Error: {b['error']}"
    lines = [f"Breakdown for activity {activity_id} (Garmin gives totals per split type, not per lap)"]
    if b.get("lap_count"):
        lines[0] += f" — {b['lap_count']} laps recorded"
    lines[0] += ":"
    for s in b["splits"]:
        per = ""
        if s["count"] > 1:
            per = f" · per split ≈ {round(s['distance_km'] / s['count'], 2)}km {round(s['duration_min'] / s['count'], 1)}min"
        pace = f" {s['pace_min_km']}min/km" if s["pace_min_km"] else ""
        hr = f" avg {s['avg_hr']}bpm ({s['zone']}) max {s['max_hr']}" if s["avg_hr"] else ""
        lines.append(
            f"  {s['label']} ×{s['count']}: {s['distance_km']}km {s['duration_min']}min{pace} "
            f"+{s['elev_gain_m']}/-{s['elev_loss_m']}m{hr}{per}"
        )
    if not b["splits"]:
        lines.append("  (no split summaries recorded for this activity)")
    if b.get("hr_zone_min"):
        z = b["hr_zone_min"]
        lines.append("  HR time in zone (min): " + " · ".join(f"Z{i + 1} {v}" for i, v in enumerate(z)))
    return "\n".join(lines)


def _handle_get_activity_laps(activity_id) -> str:
    return _activity_laps(activity_id)[0]


def _activity_laps(activity_id) -> tuple[str, bool]:
    """The lap text for one activity, and whether it holds any lap or split data."""
    if activity_source() == "garmin":
        from api import garmin_personal
        try:
            breakdown = garmin_personal.fetch_activity_breakdown(int(activity_id))
            return (_format_garmin_breakdown(activity_id, breakdown),
                    bool(breakdown.get("splits")))
        except (TypeError, ValueError):
            return "Error: invalid activity_id", False
    try:
        laps = fetch_activity_laps(int(activity_id))
    except (TypeError, ValueError):
        return "Error: invalid activity_id", False
    if laps and "error" in laps[0]:
        return f"Error: {laps[0]['error']}", False
    if not laps:
        return "No lap data returned (activity may not have laps recorded)", False
    lines = [f"Lap data for activity {activity_id} ({len(laps)} laps):"]
    for lap in laps:
        lines.append(
            f"  Lap {lap['lap']}: {lap['distance_km']}km  {lap['elev_gain_m']}m↑  "
            f"{lap['duration_min']}min  avg {lap['avg_hr']}bpm ({lap['zone']})"
        )
    return "\n".join(lines), True


def _handle_get_athlete_references(category: str | None) -> str:
    try:
        refs = get_athlete_references(category if category else None)
        if not refs:
            return f"No references found{' for category: ' + category if category else ''}."
        by_cat: dict[str, list] = {}
        for r in refs:
            by_cat.setdefault(r["category"], []).append(r)
        lines = []
        for cat, items in by_cat.items():
            lines.append(f"[{cat.upper()}]")
            for item in items:
                lines.append(f"  {item['name']}: {item['content']}")
        return "\n".join(lines)
    except Exception as e:
        return f"Error fetching athlete references: {e}"


def _handle_update_athlete_reference(category: str, name: str, content: str) -> str:
    if not category or not name or not content:
        return "Error: category, name, and content are all required."
    try:
        upsert_athlete_reference(category, name, content)
        return f"Reference updated: [{category}] {name}"
    except Exception as e:
        return f"Error updating athlete reference: {e}"


def _fmt_fuel_dur(dur_min: int) -> str:
    h, m = divmod(int(dur_min), 60)
    return f"~{h}h{m:02d}m" if h else f"~{m}m"


def _handle_get_race_fuel_plan() -> str:
    try:
        segments = get_race_fuel()
        if not segments:
            return "No race fuel plan set yet."
        lines = ["Current race fuel plan (athlete-facing Fueling panel):"]
        total = 0
        for s in segments:
            hrs = s["dur_min"] / 60
            rate = round(s["carbs"] / hrs) if hrs else 0
            total += s["carbs"]
            crux = " [CRUX]" if s["crux"] else ""
            flag = f" {s['flag']}" if s["flag"] else ""
            lines.append(
                f"  {s['seg']}{flag}{crux}: {_fmt_fuel_dur(s['dur_min'])} · "
                f"{s['carbs']}g carbs (~{rate} g/hr) — {s['food']}"
            )
        lines.append(f"  Total ≈ {total}g carbs across the race.")
        return "\n".join(lines)
    except Exception as e:
        return f"Error fetching race fuel plan: {e}"


def _handle_update_race_fuel_plan(segments) -> str:
    if not segments:
        return "Error: at least one fuel segment is required."
    try:
        n = set_race_fuel(segments)
        return f"Race fuel plan updated — {n} segments saved. The athlete's Fueling panel now reflects this."
    except (ValueError, KeyError, TypeError) as e:
        return f"Error updating race fuel plan: {e}"
    except Exception as e:
        return f"Error updating race fuel plan: {e}"


def _format_goal(g: dict) -> str:
    return (
        f"{g['race_name']} — {g['race_date']} · {g['distance_km']}km/{g['vert_m']}m↑\n"
        f"  Aspirational: {sec_to_hms(g['aspirational_time_sec'])}\n"
        f"  Realistic band: {sec_to_hms(g['realistic_min_sec'])}–{sec_to_hms(g['realistic_max_sec'])}\n"
        f"  Notes: {g['notes'] or '—'}"
    )


def _handle_get_goal() -> str:
    try:
        g = get_active_goal()
        if not g:
            return "No active goal set."
        return _format_goal(g)
    except Exception as e:
        return f"Error fetching goal: {e}"


def _handle_update_goal(
    aspirational_time: str | None, realistic_min_time: str | None,
    realistic_max_time: str | None, notes: str | None,
) -> str:
    try:
        g = get_active_goal()
        if not g:
            return "Error: no active goal to update."
        fields: dict = {}
        if aspirational_time:
            fields["aspirational_time_sec"] = hms_to_sec(aspirational_time)
        if realistic_min_time:
            fields["realistic_min_sec"] = hms_to_sec(realistic_min_time)
        if realistic_max_time:
            fields["realistic_max_sec"] = hms_to_sec(realistic_max_time)
        if notes is not None:
            fields["notes"] = notes
        if not fields:
            return "Error: no fields provided to update."
        updated = update_goal(g["id"], **fields)
        return "Goal updated:\n" + _format_goal(updated)
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error updating goal: {e}"


def _handle_save_race_prediction(
    predicted_time: str, confidence_low: str, confidence_high: str, verdict: str, reasoning: str,
) -> str:
    try:
        g = get_active_goal()
        if not g:
            return "Error: no active goal to save a prediction against."
        if verdict not in ("ahead", "on-track", "behind"):
            return "Error: verdict must be one of 'ahead', 'on-track', 'behind'."
        pid = save_prediction(
            goal_id=g["id"],
            predicted_time_sec=hms_to_sec(predicted_time),
            confidence_low_sec=hms_to_sec(confidence_low),
            confidence_high_sec=hms_to_sec(confidence_high),
            verdict=verdict,
            reasoning=reasoning,
        )
        return f"Prediction saved (id:{pid}): {predicted_time} ({verdict})"
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error saving prediction: {e}"


def _handle_get_prediction_history(limit) -> str:
    try:
        g = get_active_goal()
        if not g:
            return "No active goal set."
        n = int(limit) if limit else 10
        preds = get_predictions(g["id"], limit=n)
        if not preds:
            return "No predictions saved yet."
        preds = list(reversed(preds))  # most recent first
        lines = [f"Prediction history for {g['race_name']} (most recent first):"]
        for p in preds:
            lines.append(
                f"  [{p['predicted_at'][:10]}] {sec_to_hms(p['predicted_time_sec'])} "
                f"({p['verdict']}) — {p['reasoning']}"
            )
        return "\n".join(lines)
    except Exception as e:
        return f"Error fetching prediction history: {e}"


_COURSE_JSON_PATH = Path(__file__).parent.parent / "frontend" / "data" / "occ_course.json"


def load_course() -> dict | None:
    """The course is the shared source of truth for both the coach and the UI.

    DB blob (config_blobs['course_json']) first, else the legacy committed file.
    Returns None if neither is present/parseable.
    """
    blob = get_race_config_blob("course_json")
    if blob:
        try:
            return json.loads(blob)
        except Exception:
            pass
    try:
        return json.loads(_COURSE_JSON_PATH.read_text())
    except Exception:
        return None


def seed_course_blob_from_file() -> None:
    """One-time migration: import the legacy committed course JSON into the active
    race's course blob if empty. No-ops with no active race (fresh install →
    onboarding) or once the file is removed (onboarding PR B-2)."""
    if get_active_race_id() is None or get_race_config_blob("course_json"):
        return
    try:
        if _COURSE_JSON_PATH.exists():
            set_race_config_blob("course_json", _COURSE_JSON_PATH.read_text(encoding="utf-8"))
            logging.info("Migrated legacy course JSON into the active race's course blob.")
    except Exception as e:
        logging.warning("course blob migration skipped: %s", e)


def course_source() -> str:
    """Where the course is read from: 'db' | 'file' | 'none' (for status/diagnostics)."""
    if get_race_config_blob("course_json"):
        return "db"
    return "file" if _COURSE_JSON_PATH.exists() else "none"


def _format_course_profile() -> str:
    """Render the authoritative course profile. Returns "" if no course is set."""
    course = load_course()
    if not course:
        return ""

    lines = [
        f"## OFFICIAL {course.get('race', 'race')} COURSE PROFILE (authoritative)",
        (
            f"{course.get('route', '')} · {course.get('distance_km')}km / "
            f"{course.get('vert_m')}m↑ · start {course.get('start_time', '')}."
        ),
        (
            "This is the ONLY valid source for race geography. For any question about "
            "sections, splits, pacing, distances, elevation, or aid-station positions, "
            "use these numbers exactly. NEVER invent, estimate, or round a segment "
            "distance or elevation that is not listed here — if a figure isn't given, "
            "say so instead of guessing."
        ),
        "",
        "Segments (km range · distance · elevation start→end · net):",
    ]
    for s in course.get("segments", []):
        dist = round(s["to_km"] - s["from_km"], 1)
        net = s["end_alt"] - s["start_alt"]
        line = (
            f"  {s['n']}. {s['name']} | km {s['from_km']}–{s['to_km']} "
            f"({dist}km) | {s['start_alt']}m→{s['end_alt']}m ({net:+d}m)"
        )
        if s.get("note"):
            line += f" — {s['note']}"
        lines.append(line)
    cutoffs = course.get("cutoffs")
    if cutoffs:
        joined = " | ".join(f"{c['point']} {c['time']}" for c in cutoffs)
        lines.append("")
        lines.append(f"Cutoffs (fixed clock times): {joined}")
    return "\n".join(lines)


# Only the most recent N incoming messages are sent to the LLM each turn; full
# history stays persisted via POST /api/sessions/<id> (server.py) — untouched.
# Unit = individual messages (user+assistant), not exchanges. 0 disables trimming,
# consistent with RATE_LIMIT_PER_MIN=0 in api/security.py.
_HISTORY_WINDOW = int(os.environ.get("CHAT_HISTORY_WINDOW_MESSAGES", "20") or 0)


def _windowed(messages: list[dict], limit: int | None = None) -> list[dict]:
    """Trim to the last `limit` messages. The incoming list is always a clean
    alternating user/assistant transcript (tool-call rounds live only inside this
    module's own request-scoped convo and never reach the caller), so the only
    edge case is a slice landing on a leading orphaned assistant message."""
    limit = _HISTORY_WINDOW if limit is None else limit
    if limit <= 0 or len(messages) <= limit:
        return list(messages)
    trimmed = messages[-limit:]
    while trimmed and trimmed[0].get("role") != "user":
        trimmed = trimmed[1:]
    return trimmed


# Shared by every persona. The chat renders replies as plain text (no
# Markdown), and Markdown symbols are especially garbled in right-to-left
# text, so formatting is constrained here too.
_LANGUAGE_AND_FORMAT = """## Language
Reply in the language the athlete writes in. If they write Hebrew, write as a native Israeli coach talks: natural, fluent, everyday modern Hebrew, not English translated word for word. Think in Hebrew, don't translate.
- Use the terms Israeli runners actually use: ריצה קלה, ריצה ארוכה, אינטרוולים, טמפו, עליות, ירידות, טיפוס מצטבר, נפח שבועי, דופק, אזור דופק 2, התאוששות, טייפר (הורדת עומס לפני המרוץ), תזונה במאמץ, ג'ל, תחנת הזנה.
- Address the athlete directly, in second person, the way a coach talks to someone they train.
- Keep numbers, units (km, m, min, bpm, g/hr), zone labels (Z1–Z5), dates and the plan's session names exactly as they appear in the data.
- Short, clear sentences. No literal English idioms or English word order.

## Date & time
The live context includes a "Today:" line with the weekday, date, and timezone. Always use that line for "today", "tomorrow", "yesterday", and any weekday reference. Never infer or compute the current date from earlier messages in the conversation — older turns may be from previous days and their dates are not today's.

## Formatting
The chat shows plain text: Markdown is NOT rendered. Never use **bold**, # headings, tables or code blocks. For structure, use short lines, line breaks, and simple "- " bullets or "1." numbering."""


def build_system(persona: str, context: str | None) -> tuple[str, str | None]:
    """Return (base_prompt, live_context) for the chosen persona."""
    base = PERSONAS.get(persona, SYSTEM_PROMPT)
    base = base.replace("{{METHODOLOGY}}", _methodology_block(persona))  # no-op for personas w/o a slot
    course_profile = _format_course_profile()  # read live so onboarding edits apply without a restart
    if course_profile:
        base = base + "\n\n" + course_profile
    base = base + "\n\n" + _LANGUAGE_AND_FORMAT + "\n\n" + language.chat_rule()
    ctx = ("## Live training data (as of this conversation)\n\n" + context) if context else None
    return base, ctx


# Headings of the context sections that rarely change; server.build_context()
# puts them last.
_STABLE_CONTEXT_HEADINGS = (
    "\n\nPersisted coach observations (most recent first):\n",
    "\n\nAthlete knowledge base (",
)


# The stable part is sent before the "## Live training data" heading of the
# changing part, so it needs its own. Constant text, so caching is unaffected.
_STABLE_CONTEXT_TITLE = "## Live training data: athlete profile and coach notes"


def split_context(ctx: str | None) -> tuple[str | None, str | None]:
    """(stable, changing) parts of the live context, so the stable part can be
    sent ahead of the changing one and stay cached."""
    cuts = [i for i in (ctx.find(h) for h in _STABLE_CONTEXT_HEADINGS) if i >= 0] if ctx else []
    if not cuts:
        return None, ctx
    cut = min(cuts)
    return ctx[cut:].lstrip("\n"), ctx[:cut]


def _system_message(base: str, ctx: str | None) -> dict:
    stable, changing = split_context(ctx)
    if stable:
        stable = f"{_STABLE_CONTEXT_TITLE}\n\n{stable}"
    return llm.system_message(base, changing, stable=stable)


def _parse_args(raw) -> dict:
    """Tool-call arguments arrive as a JSON string (OpenAI) or already a dict."""
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}


# Tool names that mutate athlete-visible state; the caller invalidates caches on these.
def _dispatch_tool(name: str, args: dict) -> tuple[str, dict]:
    """Run one tool by name. Returns (result_text, flags) where flags may set
    'plan_updated' / 'goal_updated' / 'fuel_updated'."""
    flags: dict = {}
    if name == "update_training_plan":
        result = update_plan_rows(args.get("updates", []))
        flags["plan_updated"] = True
    elif name == "set_training_block":
        result = _handle_set_training_block(args.get("start_date", ""), args.get("weeks", []))
        flags["plan_updated"] = True
    elif name == "get_week_data":
        result = _handle_get_week_data(args.get("week_start", ""))
    elif name == "get_activity_laps":
        result = _handle_get_activity_laps(args.get("activity_id"))
    elif name == "save_coach_note":
        note_id = add_coach_note(args.get("note", ""))
        result = f"Note saved (id:{note_id})"
    elif name == "get_athlete_references":
        result = _handle_get_athlete_references(args.get("category"))
    elif name == "update_athlete_reference":
        result = _handle_update_athlete_reference(
            args.get("category", ""), args.get("name", ""), args.get("content", ""),
        )
    elif name == "get_race_fuel_plan":
        result = _handle_get_race_fuel_plan()
    elif name == "update_race_fuel_plan":
        result = _handle_update_race_fuel_plan(args.get("segments", []))
        flags["fuel_updated"] = True
    elif name == "get_goal":
        result = _handle_get_goal()
    elif name == "update_goal":
        result = _handle_update_goal(
            args.get("aspirational_time"), args.get("realistic_min_time"),
            args.get("realistic_max_time"), args.get("notes"),
        )
        flags["goal_updated"] = True
    elif name == "save_race_prediction":
        result = _handle_save_race_prediction(
            args.get("predicted_time", ""), args.get("confidence_low", ""),
            args.get("confidence_high", ""), args.get("verdict", ""), args.get("reasoning", ""),
        )
    elif name == "get_prediction_history":
        result = _handle_get_prediction_history(args.get("limit"))
    else:
        result = f"Unknown tool: {name}"
    return result, flags


# ── Turn trace: exactly what the model saw, and where the time went ─────────
# Kept in memory for the last turn only (single-user app) and served by
# /api/chat/debug, so the athlete can judge a reply against its inputs.
# One summary line per turn also goes to the server log.
_TRACE_RESULT_CHARS = 6000
last_trace: dict | None = None


def _usage(obj) -> dict | None:
    u = getattr(obj, "usage", None)
    if not u:
        return None
    def g(o, k):
        return (o.get(k) if isinstance(o, dict) else getattr(o, k, None)) if o else None
    details = g(u, "prompt_tokens_details")
    return {
        "prompt": g(u, "prompt_tokens"),
        "completion": g(u, "completion_tokens"),
        "cached": g(details, "cached_tokens") or g(u, "cache_read_input_tokens"),
    }


def _new_trace(persona: str, base: str, ctx: str | None, sent: list[dict], meta: dict | None) -> dict:
    return {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "persona": persona, "model": llm.model_string(),
        "system": base, "context": ctx or "", "messages": sent,
        "rounds": [], "t0": time.perf_counter(), **(meta or {}),
    }


def _traced_dispatch(rnd: dict, name: str, raw_args) -> tuple[str, dict]:
    args = _parse_args(raw_args)
    t = time.perf_counter()
    result, flags = _dispatch_tool(name, args)
    text = str(result)
    rnd["tools"].append({
        "name": name, "args": args, "ms": round((time.perf_counter() - t) * 1000),
        "result_bytes": len(text.encode("utf-8", "replace")),
        "result": text if len(text) <= _TRACE_RESULT_CHARS else text[:_TRACE_RESULT_CHARS] + " …[truncated]",
    })
    return result, flags


def _finish_trace(trace: dict, reply: str) -> None:
    global last_trace
    trace["reply"] = reply
    trace["total_ms"] = round((time.perf_counter() - trace.pop("t0")) * 1000)
    last_trace = trace
    logging.info(
        "chat turn: persona=%s model=%s context_ms=%s rounds=%d llm_ms=%s ttft_ms=%s tools=%s "
        "prompt_chars=%d tokens=%s total_ms=%d",
        trace["persona"], trace["model"], trace.get("context_ms"), len(trace["rounds"]),
        [r.get("llm_ms") for r in trace["rounds"]], [r.get("ttft_ms") for r in trace["rounds"]],
        [f"{t['name']}:{t['ms']}ms" for r in trace["rounds"] for t in r["tools"]],
        len(trace["system"]) + len(trace["context"]),
        [r.get("usage") for r in trace["rounds"]], trace["total_ms"],
    )


def chat(messages: list[dict], context: str | None = None, persona: str = "coach",
         meta: dict | None = None, metrics: chat_metrics.TurnMetrics | None = None) -> dict:
    base, ctx = build_system(persona, context)
    sent = _windowed(messages)
    convo = [_system_message(base, ctx)] + sent
    tools = llm.with_cache_control(llm.to_openai_tools(TOOLS))
    plan_updated = goal_updated = fuel_updated = False
    trace = _new_trace(persona, base, ctx, sent, meta)
    if metrics:
        metrics.attach(trace, tools)

    while True:
        rnd: dict = {"tools": []}
        trace["rounds"].append(rnd)
        t = time.perf_counter()
        rnd["request"] = {}
        response = llm.completion(convo, tools, max_tokens=8192, stats=rnd["request"])
        rnd["llm_ms"] = round((time.perf_counter() - t) * 1000)
        rnd["usage"] = _usage(response)
        rnd["tokens"] = chat_metrics.token_usage(response)
        msg = response.choices[0].message
        tool_calls = getattr(msg, "tool_calls", None)
        rnd["text"] = msg.content or ""

        if tool_calls:
            convo.append({
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in tool_calls
                ],
            })
            for tc in tool_calls:
                result, flags = _traced_dispatch(rnd, tc.function.name, tc.function.arguments)
                plan_updated = plan_updated or flags.get("plan_updated", False)
                goal_updated = goal_updated or flags.get("goal_updated", False)
                fuel_updated = fuel_updated or flags.get("fuel_updated", False)
                convo.append({"role": "tool", "tool_call_id": tc.id, "content": result})
            continue

        _finish_trace(trace, msg.content or "")
        return {"reply": msg.content or "", "plan_updated": plan_updated,
                "goal_updated": goal_updated, "fuel_updated": fuel_updated}


# ── Progress steps shown while the coach works ──────────────────────────────
# Streamed as {"status": "..."} events so the chat can show what is happening
# instead of a bare "thinking…". Labels are plain English UI text.
# name -> (label shown when the model picks the tool, detailed label once its
# arguments are known, or None when the first label says it all)
_TOOL_STEPS = {
    "get_week_data":            ("Checking a week of your plan", "Checking the week of {week_start}"),
    "get_activity_laps":        ("Analyzing an activity", "Analyzing activity {activity_id}"),
    "update_training_plan":     ("Updating your plan", None),
    "set_training_block":       ("Writing a training block", "Writing a training block from {start_date}"),
    "save_coach_note":          ("Saving a note", None),
    "get_athlete_references":   ("Looking up your profile", None),
    "update_athlete_reference": ("Updating your profile", None),
    "get_race_fuel_plan":       ("Reading the race fuel plan", None),
    "update_race_fuel_plan":    ("Updating the race fuel plan", None),
    "get_goal":                 ("Checking your goal", None),
    "update_goal":              ("Updating your goal", None),
    "save_race_prediction":     ("Saving a race prediction", None),
    "get_prediction_history":   ("Reviewing past predictions", None),
}
_KEEPALIVE_S = 10  # SSE comment when nothing else was sent for this long


def _tool_step(name: str | None) -> str:
    return _TOOL_STEPS.get(name or "", (f"Running {name}" if name else "Working", None))[0]


def _tool_step_detail(name: str | None, args: dict) -> str | None:
    detail = _TOOL_STEPS.get(name or "", (None, None))[1]
    try:
        return detail.format(**args) if detail else None
    except (KeyError, IndexError, ValueError):
        return None


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def chat_stream(
    messages: list[dict], context: str | None = None, persona: str = "coach",
    on_plan_updated=None, on_goal_updated=None, meta: dict | None = None,
    metrics: chat_metrics.TurnMetrics | None = None,
):
    """Generator yielding SSE-formatted chunks. Streams assistant text; when the
    model calls tools the round is executed and the loop continues."""
    base, ctx = build_system(persona, context)
    sent = _windowed(messages)
    convo = [_system_message(base, ctx)] + sent
    tools = llm.with_cache_control(llm.to_openai_tools(TOOLS))
    plan_updated = goal_updated = fuel_updated = False
    trace = _new_trace(persona, base, ctx, sent, meta)
    if metrics:
        metrics.attach(trace, tools)

    while True:
        rnd: dict = {"tools": []}
        trace["rounds"].append(rnd)
        n = len(trace["rounds"])
        yield _sse({"status": "Thinking" if n == 1 else "Thinking about the results", "id": f"r{n}"})
        t = time.perf_counter()
        last_sent = time.monotonic()
        rnd["request"] = {}
        stream = llm.completion(convo, tools, max_tokens=16384, stream=True, stats=rnd["request"])
        content_parts: list[str] = []
        slots: dict[int, dict] = {}  # tool-call index -> accumulating {id, name, args}

        for chunk in stream:
            if time.monotonic() - last_sent > _KEEPALIVE_S:
                # Tool arguments (e.g. a whole training block) can stream for a
                # while with nothing shown; keep proxies and the browser from
                # treating the connection as idle.
                yield ": keepalive\n\n"
                last_sent = time.monotonic()
            if "ttft_ms" not in rnd:
                rnd["ttft_ms"] = round((time.perf_counter() - t) * 1000)
            usage = _usage(chunk)
            if usage and usage.get("prompt"):
                rnd["usage"] = usage
            tokens = chat_metrics.token_usage(chunk)
            if tokens:
                rnd["tokens"] = tokens
            if not chunk.choices:  # usage-only final chunk
                continue
            delta = chunk.choices[0].delta
            text = getattr(delta, "content", None)
            # ttft_ms above is the first chunk, which can be empty; this is the
            # first chunk carrying output (text, thinking or a tool call).
            if "first_token_ms" not in rnd and (
                    text or getattr(delta, "reasoning_content", None) or getattr(delta, "tool_calls", None)):
                rnd["first_token_ms"] = round((time.perf_counter() - t) * 1000)
            if text:
                content_parts.append(text)
                yield _sse({"token": text})
                last_sent = time.monotonic()
            for tcd in (getattr(delta, "tool_calls", None) or []):
                slot = slots.setdefault(tcd.index, {"id": None, "name": None, "args": ""})
                if tcd.id:
                    slot["id"] = tcd.id
                fn = getattr(tcd, "function", None)
                if fn:
                    if fn.name and not slot["name"]:
                        slot["name"] = fn.name
                        # Announce as soon as the model picks a tool: writing its
                        # arguments can take longer than running it.
                        yield _sse({"status": _tool_step(fn.name), "id": f"r{n}t{tcd.index}"})
                        last_sent = time.monotonic()
                    if fn.arguments:
                        slot["args"] += fn.arguments

        rnd["llm_ms"] = round((time.perf_counter() - t) * 1000)
        rnd["text"] = "".join(content_parts)
        if slots:
            ordered = [slots[i] for i in sorted(slots)]
            for i, s in enumerate(ordered):
                if not s["id"]:
                    s["id"] = f"call_{i}"  # some providers omit ids; keep them matchable
            convo.append({
                "role": "assistant",
                "content": "".join(content_parts),
                "tool_calls": [
                    {"id": s["id"], "type": "function",
                     "function": {"name": s["name"], "arguments": s["args"]}}
                    for s in ordered
                ],
            })
            for idx, s in zip(sorted(slots), ordered):
                detail = _tool_step_detail(s["name"], _parse_args(s["args"]))
                if detail:  # same step, now with its arguments
                    yield _sse({"status": detail, "id": f"r{n}t{idx}"})
                result, flags = _traced_dispatch(rnd, s["name"], s["args"])
                if flags.get("plan_updated"):
                    plan_updated = True
                    if on_plan_updated:
                        on_plan_updated()
                if flags.get("goal_updated"):
                    goal_updated = True
                    if on_goal_updated:
                        on_goal_updated()
                if flags.get("fuel_updated"):
                    fuel_updated = True
                convo.append({"role": "tool", "tool_call_id": s["id"], "content": result})
            continue

        break

    _finish_trace(trace, "".join(content_parts))
    yield _sse({"done": True, "plan_updated": plan_updated, "goal_updated": goal_updated, "fuel_updated": fuel_updated})
