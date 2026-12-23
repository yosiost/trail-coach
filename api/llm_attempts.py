"""Record every HTTP attempt behind a model call: status, timing, rate-limit
headers.

Observed at httpx.Client.send, so it sees retries made by LiteLLM and by a
provider SDK alike. Recording is per thread and only active inside record().
Never records URLs, request or response bodies, or error messages.

Limit: with LLM_PROVIDER=gemini and stream=True no attempts are recorded (seen in
QA's local test of PR #38), probably because LiteLLM sends the request only when
the stream is first read, after record() has exited. An empty list there does not
mean no request was made.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager

_local = threading.local()
_install_lock = threading.Lock()


def _headers(response) -> dict[str, str]:
    return {name: value for name, value in response.headers.items()
            if name == "retry-after" or name.startswith("anthropic-ratelimit-")}


def _install() -> None:
    import httpx

    with _install_lock:
        original = httpx.Client.send
        if getattr(original, "_records_attempts", False):
            return

        def send(client, request, *args, **kwargs):
            attempts = getattr(_local, "attempts", None)
            if attempts is None or request.method != "POST":
                return original(client, request, *args, **kwargs)
            start = time.perf_counter()
            previous_end = getattr(_local, "previous_end", None)
            attempt = {
                "status": None,
                "error_type": None,
                "wait_before_ms": None if previous_end is None else round((start - previous_end) * 1000),
                "timeout_s": request.extensions.get("timeout", {}).get("read"),
                "headers": {},
            }
            attempts.append(attempt)
            try:
                response = original(client, request, *args, **kwargs)
                attempt["status"] = response.status_code
                attempt["headers"] = _headers(response)
                return response
            except Exception as e:
                attempt["error_type"] = type(e).__name__
                raise
            finally:
                _local.previous_end = time.perf_counter()
                attempt["ms"] = round((_local.previous_end - start) * 1000)

        send._records_attempts = True
        httpx.Client.send = send


@contextmanager
def record(attempts: list):
    """Append one dict to `attempts` for each POST this thread sends."""
    try:
        _install()
    except ImportError:  # no httpx means no LLM stack; nothing to observe
        pass
    _local.attempts, _local.previous_end = attempts, None
    try:
        yield
    finally:
        _local.attempts = None
