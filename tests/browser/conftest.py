"""Headless Chromium against the app from serve.py.

Without Playwright or a Chromium these tests skip on a developer's machine and
fail in CI. Set CHROMIUM to use a particular browser binary.
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from serve import TODAY

WIDTHS = (320, 390, 1280)


def unavailable(reason: str):
    (pytest.fail if os.environ.get("CI") else pytest.skip)(reason)


@pytest.fixture(scope="session")
def app_url(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("browser-app")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # Nothing from the developer's shell or .env may reach a real service.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("STRAVA_", "GARMIN_", "GOOGLE_")) and not k.endswith("_API_KEY")}
    # Set empty rather than removed, so .env cannot fill them in.
    env.update(DATA_DIR=str(data_dir), AUTH_MODE="none", SEED_DEMO_DATA="1", FLASK_DEBUG="1",
               ATHLETE_TIMEZONE="UTC", DATABASE_URL="", LLM_API_KEY="", ANTHROPIC_API_KEY="",
               GARMIN_PERSONAL_API_KEY="", STRAVA_REFRESH_TOKEN="")
    log = data_dir / "server.log"
    url = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name("serve.py")), str(port)],
                                env=env, stdout=out, stderr=out)
        try:
            for _ in range(150):
                try:
                    urllib.request.urlopen(url, timeout=2)
                    break
                except OSError:
                    if proc.poll() is not None:
                        pytest.fail(f"app exited:\n{log.read_text()[-2000:]}")
                    time.sleep(0.2)
            else:
                pytest.fail(f"app did not start:\n{log.read_text()[-2000:]}")
            yield url
        finally:
            proc.terminate()
            proc.wait(timeout=10)


@pytest.fixture(scope="session")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        unavailable("playwright is not installed (pip install -r requirements-dev.txt)")
    with sync_playwright() as p:
        path = os.environ.get("CHROMIUM") or (
            "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None)
        try:
            chromium = p.chromium.launch(executable_path=path)
        except Exception as e:
            unavailable(f"no Chromium (playwright install chromium): {e}")
        yield chromium
        chromium.close()


@pytest.fixture
def open_app(app_url, browser):
    """open_app(width, init_script=None) -> (page, errors), loaded on Today."""
    contexts = []

    def _open(width: int, init_script: str | None = None):
        context = browser.new_context(viewport={"width": width, "height": 844},
                                      timezone_id="UTC", service_workers="block")
        contexts.append(context)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def console(message):
            url = message.location.get("url", "")
            # The browser asks for /favicon.ico by itself; the app has none. Not a script error.
            if message.type == "error" and not url.endswith("/favicon.ico"):
                errors.append(f"{message.text} {url}")

        page.on("console", console)
        page.clock.set_fixed_time(datetime(TODAY.year, TODAY.month, TODAY.day, 12, tzinfo=timezone.utc))
        if init_script:
            page.add_init_script(init_script)
        page.goto(app_url, wait_until="networkidle")
        return page, errors

    yield _open
    for context in contexts:
        context.close()
