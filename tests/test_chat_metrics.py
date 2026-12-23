"""Per-turn chat metrics: recorded for every turn, sizes and timings only."""
import json
from types import SimpleNamespace as NS

import pytest

import server
from api import chat, metrics

SECRET_MESSAGE = "zebra-message my knee hurts"
SECRET_PROMPT = "zebra-prompt"
SECRET_CONTEXT = (
    "Today: zebra-today\n"
    "Current goal: zebra-goal\n"
    "Current week: zebra-week\n\n"
    "Full plan weekly volume zebra-plan:\n\n"
    "Persisted coach observations zebra-note:\n\n"
    "Athlete knowledge base zebra-profile:"
)
USAGE = {
    "prompt_tokens": 900, "completion_tokens": 50,
    "completion_tokens_details": {"reasoning_tokens": 20},
    "prompt_tokens_details": {"cached_tokens": 800},
    "cache_creation_input_tokens": 0,
}


def _chunk(text=None, tool=None, usage=None, choices=True):
    tcs = None
    if tool:
        tcs = [NS(index=0, id="c1", function=NS(name=tool[0], arguments=tool[1]))]
    ch = [NS(delta=NS(content=text, tool_calls=tcs))] if choices else []
    return NS(choices=ch, usage=usage)


@pytest.fixture
def client(monkeypatch):
    metrics._recent.clear()
    monkeypatch.setattr(chat, "build_system", lambda p, c: (SECRET_PROMPT, SECRET_CONTEXT))
    monkeypatch.setattr(server, "_context_with_meta",
                        lambda: (SECRET_CONTEXT, {"context_ms": 12, "context_cached": False}))
    server.app.config.update(TESTING=True)
    c = server.app.test_client()
    c.post("/login", data={"password": "testpw"})
    return c


def _two_round_stream(monkeypatch):
    rounds = [
        [_chunk(tool=("get_goal", "{}")), _chunk(choices=False, usage=USAGE)],
        [_chunk(), _chunk(text="zebra-reply"), _chunk(choices=False, usage=USAGE)],
    ]
    monkeypatch.setattr(chat.llm, "completion", lambda *a, **k: iter(rounds.pop(0)))


def _post(client, path, persona="coach"):
    return client.post(path, json={"persona": persona,
                                   "messages": [{"role": "user", "content": SECRET_MESSAGE}]})


def _logged(capsys):
    return [json.loads(line.split(" ", 1)[1]) for line in capsys.readouterr().out.splitlines()
            if line.startswith("chat_turn_metrics ")]


def test_stream_turn_writes_one_complete_line(client, monkeypatch, capsys):
    _two_round_stream(monkeypatch)
    _post(client, "/api/chat/stream").get_data()
    [m] = _logged(capsys)
    assert m["status"] == "ok" and m["stream"] is True and m["persona"] == "coach"
    assert m["model"] == chat.llm.model_string() and m["thinking"] == "not_set"
    assert m["context_build_ms"] == 12 and m["context_cached"] is False
    assert set(m["context_sections"]) == {
        "persona", "today", "goal", "activities_this_week", "plan", "coach_notes", "profile",
        "tool_definitions", "history", "tool_results"}
    assert m["context_sections"]["history"] == metrics.approx_tokens(SECRET_MESSAGE)
    assert m["context_sections"]["tool_results"] > 0
    # summed over both model calls; a reported 0 stays 0
    assert (m["input_tokens"], m["output_tokens"], m["thinking_tokens"]) == (1800, 100, 40)
    assert (m["cache_read_tokens"], m["cache_write_tokens"]) == (1600, 0)
    assert len(m["model_calls"]) == 2
    for key in ("time_to_first_token_ms", "total_ms", "tool_ms", "turn_total_ms"):
        assert m[key] >= 0


def test_non_stream_turn_is_recorded(client, monkeypatch, capsys):
    response = NS(choices=[NS(message=NS(content="zebra-reply", tool_calls=None))],
                  usage={"prompt_tokens": 10, "completion_tokens": 2})
    monkeypatch.setattr(chat.llm, "completion", lambda *a, **k: response)
    assert _post(client, "/api/chat").status_code == 200
    [m] = _logged(capsys)
    assert m["stream"] is False and m["input_tokens"] == 10
    assert m["thinking_tokens"] is None and m["cache_write_tokens"] is None
    assert m["time_to_first_token_ms"] is None and m["total_ms"] >= 0


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_metrics_contain_no_message_or_prompt_text(client, monkeypatch, capsys, path):
    if path == "/api/chat":
        response = NS(choices=[NS(message=NS(content="zebra-reply", tool_calls=None))], usage=None)
        monkeypatch.setattr(chat.llm, "completion", lambda *a, **k: response)
    else:
        _two_round_stream(monkeypatch)
    _post(client, path, persona="zebra-persona").get_data()
    [m] = _logged(capsys)
    assert m["persona"] == "other"
    assert "zebra" not in json.dumps(m)
    assert "zebra" not in client.get("/api/debug/chat-metrics").get_data(as_text=True)


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_failed_turn_is_recorded_without_the_error_message(client, monkeypatch, capsys, path):
    def boom(*a, **k):
        raise TimeoutError(SECRET_MESSAGE)
    monkeypatch.setattr(chat.llm, "completion", boom)
    _post(client, path).get_data()
    [m] = _logged(capsys)
    assert m["status"] == "error" and m["error_type"] == "TimeoutError"
    assert m["context_build_ms"] == 12 and m["input_tokens"] is None
    assert "zebra" not in json.dumps(m)


def test_measurement_failure_does_not_break_the_turn(client, monkeypatch):
    _two_round_stream(monkeypatch)
    monkeypatch.setattr(metrics.TurnMetrics, "_record", lambda *a: 1 / 0)
    body = _post(client, "/api/chat/stream").get_data(as_text=True)
    assert '"done": true' in body and '"error"' not in body


def test_endpoint_requires_login():
    server.app.config.update(TESTING=True)
    r = server.app.test_client().get("/api/debug/chat-metrics")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_endpoint_keeps_last_50_turns(client, capsys):
    for i in range(metrics.MAX_TURNS + 5):
        t = metrics.TurnMetrics("coach", chat.PERSONAS, stream=True)
        t.context({"context_ms": i})
        t.finish()
    turns = client.get("/api/debug/chat-metrics").get_json()["turns"]
    assert [t["context_build_ms"] for t in turns] == list(range(5, 55))
