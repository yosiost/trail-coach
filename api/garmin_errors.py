"""What a failed Garmin Personal API call means, and when to try again."""
from __future__ import annotations

import http.client
import urllib.error

KEY_REJECTED = "Garmin rejected the Personal API key — check it hasn't expired"
MISSING_PERMISSION = "Your Garmin key is missing a permission for this data"
RATE_LIMITED = "Garmin rate limited, will retry"
UNAVAILABLE = "Garmin is temporarily unavailable, will retry"

FIRST_RETRY_SECONDS = 60


def status_of(error: Exception) -> int | None:
    return error.code if isinstance(error, urllib.error.HTTPError) else None


def describe(error: Exception) -> str | None:
    """The message for the athlete, or None when the error is none of the known
    kinds. Only a 401 says to check the key."""
    code = status_of(error)
    if code is not None:
        if code >= 500:
            return UNAVAILABLE
        return {401: KEY_REJECTED, 403: MISSING_PERMISSION, 429: RATE_LIMITED}.get(code)
    # No HTTP status: timeouts, DNS failures and dropped connections.
    if isinstance(error, (OSError, http.client.HTTPException)):
        return UNAVAILABLE
    return None


def retry_delay(failures: int, cap: int) -> int:
    """Seconds to wait after `failures` failed fetches in a row."""
    return min(FIRST_RETRY_SECONDS * 2 ** (min(failures, 20) - 1), cap)
