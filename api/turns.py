"""Chat turns that outlive their HTTP connection.

A phone suspends a backgrounded page (app switch, screen off) and drops its
open connections; Safari reports "Load failed". If the coach's reply were
produced inside the request, the reply would be lost and the user would
have to send the message again, paying for the whole turn twice.

Instead each turn runs in its own thread and appends its SSE events to an
in-memory buffer keyed by a client-chosen turn id. The request only follows
that buffer, so when the connection drops the turn keeps going, and the
page, once visible again, resumes from the last event it received.

Buffers live in process memory: gunicorn runs one worker (gunicorn.conf.py).
A restart loses them, and the client then offers Retry as before.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable, Iterable, Iterator

KEEPALIVE_S = 10       # SSE comment while following a turn that sends nothing
KEEP_FINISHED_S = 900  # how long a finished turn can still be resumed
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class Turn:
    def __init__(self) -> None:
        self.events: list[str] = []  # each one "data: {...}\n\n" chunk
        self.done = False
        self.finished_at = 0.0
        self.cond = threading.Condition()

    def _append(self, chunk: str) -> None:
        with self.cond:
            self.events.append(chunk)
            self.cond.notify_all()

    def _finish(self) -> None:
        with self.cond:
            self.done = True
            self.finished_at = time.monotonic()
            self.cond.notify_all()


_turns: dict[str, Turn] = {}
_lock = threading.Lock()


def valid_id(turn_id) -> bool:
    return isinstance(turn_id, str) and bool(_ID_RE.match(turn_id))


def _prune() -> None:
    now = time.monotonic()
    for tid in [t for t, turn in _turns.items()
                if turn.done and now - turn.finished_at > KEEP_FINISHED_S]:
        del _turns[tid]


def get(turn_id: str) -> Turn | None:
    with _lock:
        return _turns.get(turn_id)


def start(turn_id: str, produce: Callable[[], Iterable[str]]) -> Turn:
    """Run produce() in a background thread, buffering its data events.
    A second start with the same id returns the running turn (no rerun)."""
    with _lock:
        _prune()
        existing = _turns.get(turn_id)
        if existing is not None:
            return existing
        turn = _turns[turn_id] = Turn()

    def run() -> None:
        try:
            for chunk in produce():
                # Keepalives are the follower's job; buffer only data events,
                # one per chunk, so the client's event count is an index here.
                if chunk.startswith("data: "):
                    turn._append(chunk)
        except Exception:
            # produce() reports its own errors as events; this is a last resort.
            logging.exception("chat turn %s crashed", turn_id)
            turn._append('data: {"error": "The coach stopped unexpectedly."}\n\n')
        finally:
            turn._finish()

    threading.Thread(target=run, name=f"turn-{turn_id[:8]}", daemon=True).start()
    return turn


def follow(turn: Turn, start_at: int = 0) -> Iterator[str]:
    """Yield the turn's events from index start_at, then new ones as they
    arrive, until it is done. Sends a keepalive comment when idle."""
    i = max(0, start_at)
    while True:
        with turn.cond:
            if i >= len(turn.events) and not turn.done:
                turn.cond.wait(KEEPALIVE_S)
            batch = turn.events[i:]
            done = turn.done
        if batch:
            i += len(batch)
            yield "".join(batch)
        elif done:
            return
        else:
            yield ": keepalive\n\n"
