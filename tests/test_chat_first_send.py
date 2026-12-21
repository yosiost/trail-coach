"""First send after a cold start: a swallowed POST must be recoverable.

The client resumes a turn after a dropped connection. If the POST itself was
lost (proxy/cold start), there is no turn to resume, so the client re-sends the
same body under the same turn id. These tests cover the server half of that
path and the client's one-shot decision.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


def _ev(n):
    return f'data: {{"token": "{n}"}}\n\n'


def test_lost_post_recovers_by_reposting_same_turn_id(monkeypatch):
    import server
    monkeypatch.setattr(server, "ai_chat_stream",
                        lambda *a, **k: iter([_ev("a"), 'data: {"done": true}\n\n']))
    server.app.config.update(TESTING=True)
    c = server.app.test_client()
    c.post("/login", data={"password": "testpw"})

    tid = "route-lost-post-0001"
    body = {"messages": [{"role": "user", "content": "hi"}], "turn_id": tid}

    # The first POST was swallowed before it reached the app: the resume has
    # nothing to find, exactly like the reported first-send failure.
    assert c.get(f"/api/chat/stream/{tid}?from=0").status_code == 404

    # Client re-POSTs the same payload/turn id, then resumes from event 0.
    posted = c.post("/api/chat/stream", json=body).get_data(as_text=True)
    expected = ('data: {"status": "Reading your training data", "id": "ctx"}\n\n'
                + _ev("a") + 'data: {"done": true}\n\n')
    assert posted == expected
    assert c.get(f"/api/chat/stream/{tid}?from=0").get_data(as_text=True) == expected

    # A further POST with the same id must not start a second turn.
    assert c.post("/api/chat/stream", json=body).get_data(as_text=True) == expected


def test_client_reposts_only_a_lost_post_once():
    """Execute the shipped decision function from app.js (skip without node)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")

    src = (Path(__file__).parents[1] / "frontend/js/app.js").read_text()
    fn = re.search(r"function shouldRepostLostTurn\([^)]*\)\s*\{[^}]*\}", src)
    assert fn, "app.js must define shouldRepostLostTurn"

    harness = fn.group(0) + """
const cases = [
  [true,  false, true],   // POST threw, first retry
  [true,  true,  false],  // never re-send twice
  [false, false, false],  // POST answered: the turn exists, just resume
  [null,  false, false],
];
for (const [failed, reposted, want] of cases) {
  const got = shouldRepostLostTurn(failed, reposted);
  if (got !== want) {
    throw new Error(`shouldRepostLostTurn(${failed}, ${reposted}) = ${got}, want ${want}`);
  }
}
"""
    out = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=10)
    assert out.returncode == 0, out.stderr
