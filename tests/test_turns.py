"""Chat turns run off the request thread so a dropped stream can resume."""
import threading

from api import turns


def _ev(n):
    return f'data: {{"token": "{n}"}}\n\n'


def test_follow_replays_from_index_and_skips_keepalives():
    gate = threading.Event()

    def produce():
        yield _ev(0)
        yield ": keepalive\n\n"
        yield _ev(1)
        gate.wait(5)
        yield _ev(2)

    t = turns.start("turn-replay-1", produce)
    gate.set()
    assert "".join(turns.follow(t, 0)) == _ev(0) + _ev(1) + _ev(2)
    # A resumed follower gets only what it missed.
    assert "".join(turns.follow(t, 2)) == _ev(2)
    assert "".join(turns.follow(t, 9)) == ""


def test_turn_keeps_running_after_follower_drops():
    gate = threading.Event()
    produced = []

    def produce():
        yield _ev(0)
        gate.wait(5)
        produced.append("rest")
        yield _ev(1)

    t = turns.start("turn-drop-1", produce)
    f = turns.follow(t, 0)
    assert next(f) == _ev(0)
    f.close()  # the phone dropped the connection
    gate.set()
    assert "".join(turns.follow(t, 1)) == _ev(1)
    assert produced == ["rest"]


def test_same_id_does_not_rerun():
    calls = []

    def produce():
        calls.append(1)
        yield _ev(0)

    a = turns.start("turn-dup-1", produce)
    b = turns.start("turn-dup-1", produce)
    list(turns.follow(a))
    assert a is b and calls == [1]


def test_crash_becomes_error_event():
    def produce():
        yield _ev(0)
        raise RuntimeError("boom")

    out = "".join(turns.follow(turns.start("turn-crash-1", produce)))
    assert out.startswith(_ev(0)) and '"error"' in out


def test_valid_id():
    assert turns.valid_id("0b9f6c1e-1d2a-4c3b-9a8e-7f6d5c4b3a21")
    assert not turns.valid_id("short")
    assert not turns.valid_id("../etc/passwd")
    assert not turns.valid_id(None)


def test_resume_route(monkeypatch):
    import server
    monkeypatch.setattr(server, "ai_chat_stream",
                        lambda *a, **k: iter([_ev("a"), 'data: {"done": true}\n\n']))
    server.app.config.update(TESTING=True)
    c = server.app.test_client()
    c.post("/login", data={"password": "testpw"})
    tid = "route-resume-0001"
    first = c.post("/api/chat/stream", json={"messages": [{"role": "user", "content": "hi"}],
                                             "turn_id": tid}).get_data(as_text=True)
    assert '"done": true' in first
    # Events: 0 = context status, 1 = token, 2 = done. Resume after the token.
    again = c.get(f"/api/chat/stream/{tid}?from=2").get_data(as_text=True)
    assert again == 'data: {"done": true}\n\n'
    assert c.get("/api/chat/stream/unknown-turn-xyz").status_code == 404
