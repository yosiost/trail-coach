"""Gunicorn settings, read automatically from the working directory.

The start command (Procfile / Render dashboard) still passes --bind and
--timeout; these settings add to it.

Why threads: the default *sync* worker serves one request at a time and is
killed (WORKER TIMEOUT, connection reset) when a request runs past
--timeout. A coach turn that streams a long reply across several tool calls
can exceed 120s, which the browser reports as "Network error"; and while one
chat streams, every other request (week view, plan, a second message) queues
behind it. A gthread worker heartbeats from its main loop, so a long
streaming response is not killed, and requests run concurrently.
"""
import os
import threading

worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "8"))
# One process: in-memory caches (activity cache, context cache, chat trace)
# live per process, and the free instance has 512 MB.
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))


def post_worker_init(worker):
    """Log the LLM retry/timeout settings and load litellm, without delaying
    the first web request."""
    from api import llm
    threading.Thread(target=llm.log_settings, name="llm-settings", daemon=True).start()
