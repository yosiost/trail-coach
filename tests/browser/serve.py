"""The real app on demo data, for the browser tests. Run as a subprocess.

    python tests/browser/serve.py <port>

The athlete's date is fixed inside the demo plan, and Garmin is replaced by a few
made-up activities, so nothing leaves the machine. Needs DATA_DIR set.
"""
import os
import sys
from datetime import date
from pathlib import Path

TODAY = date(2025, 1, 15)  # Wednesday of the demo plan's W2 (Sun Jan 12 - Sat Jan 18)


def activity(id, day, type, km, minutes, vert=0, hr=None):
    return {"id": id, "date": day, "name": type, "type": type, "distance_km": km,
            "elev_gain_m": vert, "duration_min": minutes, "avg_hr": hr,
            "zone": "Z2" if hr else None}


# Monday: the planned run plus an extra with a long sport name. Tuesday: nothing,
# so its session is missed.
ACTIVITIES = [
    activity(900001, "2025-01-13", "trail_running", 9.2, 57, vert=290, hr=138),
    activity(900002, "2025-01-13", "resort_skiing_snowboarding_backcountry", 0, 45),
]


def main(port: int) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

    # Patched before server imports them by name.
    from api import athlete_time, garmin_personal, wellness
    athlete_time.athlete_today = lambda: TODAY
    garmin_personal.garmin_personal_configured = lambda: True
    garmin_personal.fetch_activities = lambda start, end: (
        [dict(a) for a in ACTIVITIES if start.isoformat() <= a["date"] <= end.isoformat()], None)
    wellness.sync = lambda *args, **kwargs: None

    # A made-up coach: the check-in on Today must not reach a model.
    from types import SimpleNamespace
    from api import llm
    reply = "Last week you ran 9 km of the plan and missed Tuesday. This week builds on it."
    llm.completion = lambda *args, **kwargs: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=reply))], usage=None)
    garmin_personal.fetch_activity_breakdown = lambda activity_id: {"splits": [], "hr_zone_min": None}

    import server
    wellness.seed_demo(TODAY)
    server._CACHE_FILE = Path(os.environ["DATA_DIR"]) / "activity_cache.json"
    server._activity_cache.clear()
    server.app.run(host="127.0.0.1", port=port, threaded=True)


if __name__ == "__main__":
    main(int(sys.argv[1]))
