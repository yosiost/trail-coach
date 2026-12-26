"""Match recorded activities to planned sessions by sport.

Activity types arrive either as Garmin typeKeys ("trail_running", "yoga",
"indoor_cycling", ...) or as Strava sport types normalized in api.strava
("running", "hiking", or the lowercased Strava name such as "yoga"). Both are
folded into a small set of categories so a planned session is marked done only
by an activity of a matching sport:

- a run session is done by a run, not by yoga or a bike ride;
- a yoga/mobility session is done by yoga, pilates or stretching;
- a rest day (or any unplanned day) with an activity counts as done.

Activities that don't match the session are still returned as extras, so the
athlete and the coach see them.
"""
import re

RUN, HIKE, BIKE, STRENGTH, MOBILITY, CROSS, OTHER = (
    "run", "hike", "bike", "strength", "mobility", "cross", "other")

_TYPE_CATEGORY = {
    # running
    "running": RUN, "trail_running": RUN, "treadmill_running": RUN,
    "track_running": RUN, "indoor_running": RUN, "street_running": RUN,
    "virtual_run": RUN, "ultra_run": RUN, "obstacle_run": RUN,
    # on foot, not running
    "hiking": HIKE, "walking": HIKE, "casual_walking": HIKE,
    "speed_walking": HIKE, "mountaineering": HIKE,
    # cycling
    "cycling": BIKE, "road_biking": BIKE, "mountain_biking": BIKE,
    "gravel_cycling": BIKE, "indoor_cycling": BIKE, "virtual_ride": BIKE,
    "e_bike_mountain": BIKE, "e_bike_fitness": BIKE,
    # strength
    "strength_training": STRENGTH, "hiit": STRENGTH, "crossfit": STRENGTH,
    # mobility
    "yoga": MOBILITY, "pilates": MOBILITY, "stretching": MOBILITY,
    "breathwork": MOBILITY, "mobility": MOBILITY,
    # other aerobic cross-training
    "elliptical": CROSS, "stair_climbing": CROSS, "swimming": CROSS,
    "lap_swimming": CROSS, "open_water_swimming": CROSS, "rowing": CROSS,
    "indoor_rowing": CROSS, "cardio": CROSS, "indoor_cardio": CROSS,
    "cross_country_skiing": CROSS, "backcountry_skiing": CROSS,
}

# Fallback for type names not listed above, checked in order.
_TYPE_HINTS = (
    ("yoga", MOBILITY), ("pilates", MOBILITY), ("stretch", MOBILITY),
    ("strength", STRENGTH), ("hiit", STRENGTH), ("weight", STRENGTH),
    ("run", RUN),
    ("hik", HIKE), ("walk", HIKE),
    ("cycl", BIKE), ("bik", BIKE), ("ride", BIKE),
    ("swim", CROSS), ("row", CROSS), ("ski", CROSS), ("elliptical", CROSS),
    ("stair", CROSS), ("cardio", CROSS),
)

# Planned-session keywords -> the category they ask for. Word-start matches
# ("\bride" so "strides" is not a bike ride).
_SESSION_KEYWORDS = (
    (MOBILITY, r"\b(yoga|mobility|pilates|stretch)"),
    (STRENGTH, r"\b(strength|gym|weights?\b|core\b|crossfit|hiit)"),
    (BIKE,     r"\b(bike|biking|cycl|ride\b|spin)"),
    (CROSS,    r"\b(cross|elliptical|swim|row\b|rowing|ski\b|skiing)"),
    (HIKE,     r"\b(hike|hiking|walk|power[- ]?hik)"),
    (RUN,      r"\b(run|jog|tempo|interval|threshold|hill|fartlek|stride|long|easy|"
               r"recovery|race|progression|vo2|track|b2b|back[- ]to[- ]back|trail|"
               r"shakeout|parkrun|aerobic|steady|marathon|ultra)"),
)

# Words that make a session a workout without saying which sport. Only used to
# tell it from a rest day; they don't affect which activity completes it.
_WORKOUT_WORDS = r"\b(workout|repeats?\b|reps?\b|sprint|speed|circuit|drills?\b|plyo|climb)"

# What else satisfies a session of a given category.
_ALSO_ACCEPTS = {
    HIKE:  {RUN},          # running a planned hike is fine
    CROSS: {BIKE, HIKE},   # any non-run aerobic work
    BIKE:  {CROSS},
}

_ON_FOOT = {RUN, HIKE}


def category(activity_type: str) -> str:
    t = (activity_type or "").strip().lower()
    if t in _TYPE_CATEGORY:
        return _TYPE_CATEGORY[t]
    for hint, cat in _TYPE_HINTS:
        if hint in t:
            return cat
    return OTHER


def session_categories(session: str) -> set[str]:
    """Categories of activity that complete this planned session. Plans are
    running plans, so a session with no recognizable sport ("Easy", "X") is a run."""
    text = (session or "").lower()
    cats = {cat for cat, rx in _SESSION_KEYWORDS if re.search(rx, text)}
    if not cats:
        cats = {RUN}
    accepted = set(cats)
    for c in cats:
        accepted |= _ALSO_ACCEPTS.get(c, set())
    return accepted


def matches_session(activity_type: str, session: str) -> bool:
    return category(activity_type) in session_categories(session)


def _has_amount(value) -> bool:
    """A plan's distance or duration cell holds a number above zero."""
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def is_rest_session(name: str, km, duration) -> bool:
    """A rest day: the name starts with "Rest", or the session has no distance,
    no duration and names no sport or workout ("Off", but not "Yoga")."""
    text = (name or "").strip().lower()
    if re.match(r"rest\b", text):
        return True
    if _has_amount(km) or _has_amount(duration):
        return False
    return not (re.search(_WORKOUT_WORDS, text)
                or any(re.search(rx, text) for _, rx in _SESSION_KEYWORDS))


def counts_toward_distance(activity_type: str) -> bool:
    """Weekly km/vert compare against a running plan: only on-foot work counts."""
    return category(activity_type) in _ON_FOOT


def label(activity_type: str) -> str:
    """Human-readable sport name: 'trail_running' -> 'Trail running'."""
    t = (activity_type or "").replace("_", " ").strip()
    return t[:1].upper() + t[1:] if t else "Activity"
