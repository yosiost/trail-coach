"""#37 — prompt order for cache hits, and per-attempt metrics. The model is a
local fake of the Anthropic API, so requests go through the real LiteLLM."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import server
from api import chat, llm, metrics

NOTES = "Persisted coach observations (most recent first):\n  [2026-12-01] zebra-note"
PROFILE = "Athlete knowledge base (always authoritative — no need to re-ask athlete):\n    zebra-profile"


def _context(today, week):
    return f"Today: {today}\nCurrent week: {week}\n\n{NOTES}\n\n{PROFILE}"


class FakeAnthropic:
    """Replies with queued statuses (then 200) and imitates prefix caching: a
    marked prefix seen before is "read", the rest up to the last mark "written".
    Sizes are characters, not tokens."""

    def __init__(self):
        self.statuses, self.bodies, self.cached = [], [], set()

    def usage(self, body):
        system = body["system"] if isinstance(body["system"], list) else []
        prefix, read, marked = "", 0, 0
        for block in body.get("tools", []) + system:
            prefix += json.dumps({k: v for k, v in block.items() if k != "cache_control"})
            if "cache_control" in block:
                marked = len(prefix)
                if prefix in self.cached:
                    read = marked
                self.cached.add(prefix)
        return {"input_tokens": 10, "output_tokens": 1,
                "cache_read_input_tokens": read, "cache_creation_input_tokens": marked - read}


@pytest.fixture
def fake(monkeypatch):
    pytest.importorskip("litellm")
    api = FakeAnthropic()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            api.bodies.append(body)
            status = api.statuses.pop(0) if api.statuses else 200
            self.send_response(status)
            if status != 200:
                self.send_header("retry-after", "7")
                self.send_header("anthropic-ratelimit-requests-remaining", "0")
                self.send_header("x-unrelated", "zebra-header")
                self.end_headers()
                self.wfile.write(b'{"type":"error","error":{"type":"rate_limit_error","message":"zebra-error"}}')
                return
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            message = {"id": "m", "type": "message", "role": "assistant", "model": body["model"],
                       "content": [], "stop_reason": None, "usage": api.usage(body)}
            for event in (
                {"type": "message_start", "message": message},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ):
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "fake")
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_port}")
    metrics._recent.clear()
    yield api
    httpd.shutdown()
    httpd.server_close()


def _turn(context):
    turn = metrics.TurnMetrics("coach", chat.PERSONAS, stream=True)
    error = None
    try:
        list(chat.chat_stream([{"role": "user", "content": "hello"}], context=context, metrics=turn))
    except Exception as e:
        error = e
    turn.finish(error)
    return metrics.recent()[-1]


@pytest.mark.parametrize("second", [
    ("Tuesday 2026-12-22", "same"),      # nothing changed
    ("Wednesday 2026-12-23", "changed"),  # new day, new activity
])
def test_second_turn_reads_from_cache(fake, second):
    first = _turn(_context("Tuesday 2026-12-22", "same"))
    again = _turn(_context(*second))
    assert first["status"] == again["status"] == "ok"
    assert first["cache_read_tokens"] == 0
    assert again["cache_read_tokens"] > 0
    if second[1] == "same":
        assert again["cache_write_tokens"] == 0
    else:  # only the changing block is written again, not persona or profile
        assert 0 < again["cache_write_tokens"] < 300


def test_request_orders_stable_parts_first_within_four_breakpoints(fake):
    _turn(_context("Tuesday 2026-12-22", "w"))
    body = fake.bodies[0]
    base, stable, changing = (b["text"] for b in body["system"])
    assert "## Language" in base
    assert stable.lstrip().startswith("## Live training data: athlete profile and coach notes\n\n")
    assert "zebra-note" in stable and "zebra-profile" in stable and "Today: Tue" not in stable
    assert "Today: Tuesday" in changing and "zebra" not in changing
    marked = [b for b in body["tools"] + body["system"] if "cache_control" in b]
    assert len(marked) == 4 and "cache_control" in body["tools"][-1]


def test_split_context_keeps_all_text():
    ctx = _context("x", "y")
    stable, changing = chat.split_context(ctx)
    assert f"{changing}\n\n{stable}" == ctx
    assert chat.split_context("Today: x") == (None, "Today: x")
    assert chat.split_context(None) == (None, None)


def test_real_context_splits_at_coach_notes(monkeypatch):
    """The split depends on build_context()'s headings."""
    monkeypatch.setattr(server, "_refresh_if_stale", lambda: None)
    monkeypatch.setattr(server, "get_coach_notes",
                        lambda limit: [{"created_at": "2026-12-01", "content": "zebra-note"}])
    stable, changing = chat.split_context(server.build_context())
    assert "zebra-note" in stable
    assert changing.startswith("Today: ") and "zebra-note" not in changing


def test_rate_limited_call_is_recorded(fake):
    fake.statuses = [429]
    record = _turn(None)
    [call] = record["model_calls"]
    assert record["status"] == "error" and record["error_type"] == "RateLimitError"
    assert (call["attempts"], call["retries"]) == (1, 0)
    [attempt] = call["http_attempts"]
    assert attempt["status"] == 429 and attempt["wait_before_ms"] is None
    assert attempt["headers"] == {"retry-after": "7", "anthropic-ratelimit-requests-remaining": "0"}
    assert attempt["timeout_s"] > 0 and attempt["ms"] >= 0
    assert "zebra" not in json.dumps(record)


def test_retries_and_waits_are_counted():
    """A client that retries after a pause, as provider SDKs do."""
    import time

    httpx = pytest.importorskip("httpx")
    from api import llm_attempts

    statuses = [529, 200]
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(statuses.pop(0))))
    attempts = []
    with llm_attempts.record(attempts):
        client.post("http://model.invalid")
        time.sleep(0.02)
        client.post("http://model.invalid")
    assert [a["status"] for a in attempts] == [529, 200]
    assert attempts[1]["wait_before_ms"] >= 15


def test_settings_are_logged(capsys):
    pytest.importorskip("litellm")
    llm.log_settings()
    line = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("llm_settings "))
    assert {"litellm_version", "num_retries", "request_timeout_s"} <= set(json.loads(line.split(" ", 1)[1]))
