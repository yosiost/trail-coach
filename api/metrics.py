"""Per-turn chat metrics: where a turn's time and tokens go.

Each turn writes one `chat_turn_metrics {json}` line to stdout (visible in the
host's logs) and is kept, for the last MAX_TURNS turns, in memory for
/api/debug/chat-metrics (gunicorn runs one worker, see gunicorn.conf.py).

Each model call also lists its HTTP attempts (see api/llm_attempts.py).

Records hold sizes, timings, fixed labels, HTTP statuses and rate-limit headers only — never message text, prompt
text, tool arguments or results, or error messages.

`*_ms` are wall-clock milliseconds. `input_tokens` is what LiteLLM reports as
prompt tokens (for Anthropic this includes cache reads and writes). Token values
the API does not report are null. `context_sections` are estimates, see
approx_tokens().
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone

from api import llm

MAX_TURNS = 50
LOG_PREFIX = "chat_turn_metrics"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens",
                "cache_read_tokens", "cache_write_tokens")

# Headings that start each section, in the order they appear in the text.
_SYSTEM_HEADINGS = (
    ("course_profile", ("## OFFICIAL ",)),
    ("language_and_format", ("## Language\n",)),
)
_CONTEXT_HEADINGS = (
    ("goal", ("Current goal:", "(could not load goal:")),
    ("activities_this_week", ("Current week:", "(could not load week data:")),
    ("plan", ("Full plan weekly volume", "(could not load plan overview:")),
    ("coach_notes", ("Persisted coach observations", "(could not load coach notes:")),
    ("profile", ("Athlete knowledge base", "(could not load athlete references:")),
)

_recent: deque = deque(maxlen=MAX_TURNS)
_lock = threading.Lock()


def approx_tokens(text: str) -> int:
    """UTF-8 bytes / 4: about chars/4 for English and chars/2 for Hebrew."""
    return (len(text.encode("utf-8", "replace")) + 3) // 4


def _split(text: str, first: str, headings) -> dict[str, int]:
    """Estimated tokens per section of `text`; sections that are absent are omitted."""
    cuts = [(first, 0)]
    pos = 0
    for name, marks in headings:
        found = [i for i in (text.find("\n" + m, pos) for m in marks) if i >= 0]
        if found:
            pos = min(found) + 1
            cuts.append((name, pos))
    ends = [start for _, start in cuts[1:]] + [len(text)]
    return {name: approx_tokens(text[start:end]) for (name, start), end in zip(cuts, ends) if end > start}


def token_usage(response) -> dict | None:
    """Token counts from a LiteLLM response or stream chunk, or None if it has none."""
    def get(obj, key):
        if obj is None:
            return None
        return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

    def first(*values):  # unlike `or`, keeps a reported 0
        return next((v for v in values if isinstance(v, int)), None)

    usage = get(response, "usage")
    if not usage or not get(usage, "prompt_tokens"):
        return None
    prompt = get(usage, "prompt_tokens_details")
    completion = get(usage, "completion_tokens_details")
    return {
        "input_tokens": first(get(usage, "prompt_tokens")),
        "output_tokens": first(get(usage, "completion_tokens")),
        "thinking_tokens": first(get(completion, "reasoning_tokens")),
        "cache_read_tokens": first(get(prompt, "cached_tokens"), get(usage, "cache_read_input_tokens")),
        "cache_write_tokens": first(get(usage, "cache_creation_input_tokens"),
                                    get(prompt, "cache_creation_tokens")),
    }


class TurnMetrics:
    """One chat turn. Create it when the request arrives, finish() it once."""

    def __init__(self, persona: str, known_personas, stream: bool) -> None:
        self._t0 = time.perf_counter()
        # The persona is client-supplied, so only known names are recorded.
        self._persona = persona if isinstance(persona, str) and persona in known_personas else "other"
        self._stream = stream
        self._context: dict = {}
        self._trace: dict | None = None
        self._tools_json = ""

    def context(self, meta: dict) -> None:
        self._context = meta

    def attach(self, trace: dict, tools: list[dict]) -> None:
        """Take a reference to the chat trace; it is read when the turn ends."""
        self._trace = trace
        self._tools_json = json.dumps(tools)

    def finish(self, error: BaseException | None = None) -> None:
        """Record the turn. Never raises: measuring must not break a reply."""
        try:
            record = self._record(error)
            with _lock:
                _recent.append(record)
            sys.stdout.write(f"{LOG_PREFIX} {json.dumps(record)}\n")
            sys.stdout.flush()
        except Exception as e:
            logging.warning("could not record chat turn metrics: %s", type(e).__name__)

    def _record(self, error) -> dict:
        total_ms = round((time.perf_counter() - self._t0) * 1000)
        trace = self._trace or {}
        calls = []
        tool_result_bytes = 0
        for rnd in trace.get("rounds", []):
            tools = rnd.get("tools", [])
            tool_result_bytes += sum(t.get("result_bytes", 0) for t in tools)
            usage = rnd.get("tokens") or {}
            request = rnd.get("request") or {}
            attempts = request.get("attempts") or []
            calls.append({
                "client_load_ms": request.get("client_load_ms"),
                "attempts": len(attempts) or None,
                "retries": len(attempts) - 1 if attempts else None,
                "http_attempts": attempts,
                "time_to_first_token_ms": rnd.get("first_token_ms"),
                "total_ms": rnd.get("llm_ms"),
                "tool_ms": sum(t.get("ms", 0) for t in tools),
                **{f: usage.get(f) for f in TOKEN_FIELDS},
            })

        def total(field):
            values = [c[field] for c in calls if c[field] is not None]
            return sum(values) if values else None

        sections = {}
        if trace:
            sections = {
                **_split(trace["system"], "persona", _SYSTEM_HEADINGS),
                **_split(trace["context"], "today", _CONTEXT_HEADINGS),
                "tool_definitions": approx_tokens(self._tools_json),
                "history": sum(approx_tokens(str(m.get("content") or "")) for m in trace["messages"]),
                "tool_results": (tool_result_bytes + 3) // 4,
            }

        return {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "status": "error" if error else "ok",
            "error_type": type(error).__name__ if error else None,
            "stream": self._stream,
            "persona": self._persona,
            "model": llm.model_string(),
            "thinking": llm.THINKING_SETTING,
            "context_build_ms": self._context.get("context_ms"),
            "context_cached": self._context.get("context_cached"),
            "context_sections": sections,
            **{f: total(f) for f in TOKEN_FIELDS},
            "time_to_first_token_ms": calls[0]["time_to_first_token_ms"] if calls else None,
            "total_ms": total("total_ms"),
            "tool_ms": total("tool_ms"),
            "turn_total_ms": total_ms,
            "model_calls": calls,
        }


def recent() -> list[dict]:
    """The last MAX_TURNS records, oldest first."""
    with _lock:
        return list(_recent)
