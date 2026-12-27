# 🏔️ Trail Coach

**An open-source, self-hostable AI trail-running coach.** Bring your own race, plan, and activity data — it coaches you toward your goal.

[![CI](https://github.com/yosiost/trail-coach/actions/workflows/ci.yml/badge.svg)](https://github.com/yosiost/trail-coach/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-f97316.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Provider-agnostic](https://img.shields.io/badge/LLM-provider--agnostic-22c55e.svg)

Trail Coach is a single-tenant web app (installable PWA) that pairs a training-plan/week engine with an AI coach that actually knows your race — its course profile, aid stations, cutoffs, and per-segment fueling. It started as a personal coach for one athlete's UTMB OCC build and has been generalized so **anyone can clone it, wire in their own LLM and race, and self-host it**.

> **👀 See it in action:** [screenshots below](#screenshots). There is no public hosted demo: run your own in a few minutes with the Deploy button below, or locally with `SEED_DEMO_DATA=1` to explore sample data.

> **🚀 Want your own, without a terminal?** [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/yosiost/trail-coach) — bring an AI key, click, done. Follow the **[step-by-step guide](docs/DEPLOY_STEP_BY_STEP.md)**.

---

## Highlights

- **🤖 Pluggable AI provider** — Anthropic, OpenAI, Gemini, Groq, or any OpenAI-compatible / local endpoint (Ollama, LM Studio, OpenRouter) via [LiteLLM](https://github.com/BerriAI/litellm). Bring your own key and model.
- **🧑‍🏫 Three coaching personas** — a **Coach** (plan + sessions), a **Dietitian** (evidence-based fueling + a per-segment race fuel plan), and an **Analyst** (data-grounded "are you on track?" predictions) — all with tool-calling over your real training data.
- **🎙️ Voice dictation** — the chat mic supports any language your browser's speech recognition supports (defaults to your browser language + English, configurable in Settings); the UI is in English, and the coach replies in the language you write in. Text it saves (plan, fuel plan, predictions) follows the **Content language** setting (default English).
- **🎛️ Build your own coach & dietitian** — each persona's methodology is yours to define: keep the generic default, **describe the expert you want and let your configured LLM draft the methodology**, or write your own. No named experts baked in.
- **🏗️ The coach builds your plan** — set your goal race and the coach generates a periodized training plan (base → build → peak → taper) toward it; *This Week*, *Full Plan*, and the race checkpoint plan all follow. Or bring your own plan CSV.
- **☀️ Today** — the tab the app opens on: last night's sleep, HRV and resting HR against your own normal (the last 60 nights, leaving out the latest week) (needs the Garmin Personal API), today's and tomorrow's sessions, yesterday's runs, and the week so far.
- **🗺️ Trail-native** — course elevation profiles, aid stations, cutoffs, climb/descent pacing, and per-segment carb planning are first-class.
- **🔐 Zero-overhead auth** — a single shared password by default (no Google Cloud project needed); optional Google OAuth.
- **🧭 First-run onboarding + Settings** — a setup wizard writes your athlete profile, goal, plan, course, activity source, and coaching style; a **Settings** page lets you retarget the race and rebuild the coach/dietitian personas anytime. No code editing.
- **🏃 Flexible activity source** — the official Garmin Personal API, Strava, or manual entry; the plan/week engine is source-agnostic.
- **☁️ SQLite or Postgres** — runs on local SQLite out of the box; point `DATABASE_URL` at managed Postgres (e.g. Neon) for cloud deploys.

---

## Screenshots

| AI coach — grounded in your real training data | Build your coach — describe it, your LLM drafts it |
|:---:|:---:|
| [![Coach chat](docs/screenshots/coach-chat.jpg)](docs/screenshots/coach-chat.jpg) | [![Persona builder](docs/screenshots/persona-builder.jpg)](docs/screenshots/persona-builder.jpg) |
| **Your race course profile** | **Guided first-run onboarding** |
| [![Course profile](docs/screenshots/course-profile.jpg)](docs/screenshots/course-profile.jpg) | [![Onboarding](docs/screenshots/onboarding.jpg)](docs/screenshots/onboarding.jpg) |

---

## Quick start (local)

Requires **Python 3.11+**.

```bash
git clone https://github.com/yosiost/trail-coach.git
cd trail-coach
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env — at minimum set:
#   LLM_PROVIDER / LLM_MODEL / LLM_API_KEY   (or ANTHROPIC_API_KEY)
#   SECRET_KEY                                (python -c "import secrets; print(secrets.token_hex(32))")
#   APP_PASSWORD                              (your login password)
#   FLASK_DEBUG=1                             (for local dev)

python server.py
```

Open <http://localhost:7432>, sign in with your `APP_PASSWORD`, and the **onboarding wizard** walks you through the rest.

> **Just want to look around?** Set `SEED_DEMO_DATA=1` to boot with a generic example athlete, goal, and course (the fictional "Skyline 50K") instead of onboarding.

---

## Deploy (cloud)

The app ships with a `Procfile` (`gunicorn server:app`) and works on any Python host — Render, Railway, Fly.io, etc.

**One-click (Render Blueprint):** click [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/yosiost/trail-coach). It reads [`render.yaml`](render.yaml), provisions a web service **and** a Postgres database, and asks for the two secrets (`APP_PASSWORD` and `LLM_API_KEY`). New to this? See the **[step-by-step guide](docs/DEPLOY_STEP_BY_STEP.md)**. Note: Render's free Postgres expires after 30 days — upgrade it or point `DATABASE_URL` at a non-expiring database before relying on it.

**Manual (any host):**

1. Create a **Postgres** database (e.g. [Neon](https://neon.tech)) and copy its connection string.
2. Create a web service from this repo. Build: `pip install -r requirements.txt`. Start: the `Procfile` is used automatically.
3. Set environment variables (see [Configuration](#configuration)) — at minimum `SECRET_KEY`, `APP_PASSWORD`, an LLM key, and `DATABASE_URL`.
4. Deploy, open the URL, sign in, and onboard.

Thinking of hosting a public sample-data demo yourself? Read the risks first in **[docs/DEMO.md](docs/DEMO.md)**.

> **Production note:** `SECRET_KEY` is **required** when not in debug — the app refuses to boot without it, so sessions are never signed with a default key.

---

## Configuration

All configuration is via environment variables (see [`.env.example`](.env.example) for the annotated list).

| Variable | Purpose |
|----------|---------|
| `LLM_PROVIDER` / `LLM_MODEL` | Provider slug + model id (e.g. `anthropic` + `claude-sonnet-4-6`, `openai` + `gpt-4o`). |
| `LLM_API_KEY` | Key for the chosen provider. Falls back to the provider's own env var (e.g. `ANTHROPIC_API_KEY`) if blank. |
| `LLM_BASE_URL` | For OpenAI-compatible / local endpoints (Ollama, LM Studio, OpenRouter). |
| `CHAT_HISTORY_WINDOW_MESSAGES` | Most recent chat messages sent to the LLM per turn (default `20`; `0` disables trimming). Full history is still saved for the UI. |
| `COACH_METHODOLOGY` / `DIETITIAN_METHODOLOGY` | `generic` (default) \| `custom` (with `*_METHODOLOGY_TEXT`). Usually set in-app via onboarding/Settings — including a "describe it, the LLM drafts it" builder — rather than here. |
| `SECRET_KEY` | Signs session cookies. **Required in production.** |
| `AUTH_MODE` | `password` (default) \| `oauth` \| `none`. |
| `APP_PASSWORD` | The login password for `AUTH_MODE=password`. |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` / `ALLOWED_EMAILS` | For `AUTH_MODE=oauth`. |
| `DATABASE_URL` | Postgres URL for cloud; blank uses local SQLite. |
| `GARMIN_PERSONAL_API_KEY` | Optional. Your own key from Garmin Connect Web → Settings → Personal API Key. Uses Garmin's official Personal API and takes precedence over Strava when set. Keys expire (30 days to 1 year): rotate it before then. |
| `ACTIVITY_POLL_SECONDS` | How old the Garmin activity cache may get before it is re-fetched (default `900`). Garmin's Personal API has no webhook, so the app polls on page load and chat. |
| `STRAVA_*` | Optional Strava integration (run `scripts/strava_setup.py`). See [Strava API terms](#strava-api-terms) before enabling. |
| `SEED_DEMO_DATA` | `1` seeds a generic demo instead of onboarding. |

### Strava API terms

> [!WARNING]
> Enabling the Strava integration sends your Strava activities to the LLM provider you configure, so the coach can reason over them. Strava's API terms restrict how API data may be used with AI. Strava's [API Agreement](https://www.strava.com/legal/api) and its [2024 update](https://press.strava.com/articles/updates-to-stravas-api-agreement) prohibit using API data to train AI models. Strava's separate API Policy (effective June 1, 2026) is reported to go further and also restrict feeding API data into AI applications at inference time, including context windows.
>
> Each self-hoster registers **their own** Strava API application and is bound by Strava's terms for it. This project ships no Strava credentials or data. Read the current terms yourself and decide whether your use complies. If in doubt, use manual activity entry instead. This is not legal advice.

---

## How it works

```
┌──────────────┐   HTTPS    ┌───────────────────────────────────────┐
│  PWA frontend │ ─────────▶ │  Flask app (server.py)                │
│  (vanilla JS) │            │  · auth gate  · onboarding  · SSE chat │
└──────────────┘            └───────────────────────────────────────┘
                                    │              │
                        ┌───────────▼──┐    ┌──────▼──────────────┐
                        │  api/llm.py   │    │  api/chat.py         │
                        │  LiteLLM      │◀───│  3 personas + tools  │
                        │  (any model)  │    │  (tool-calling loop) │
                        └───────────────┘    └──────┬──────────────┘
                                                    │
                    ┌───────────────┬───────────────┼───────────────┐
                    ▼               ▼               ▼               ▼
              api/db.py      api/strava.py    config_blobs      athlete_
              goals /        plan + week      (plan CSV,        references
              predictions    engine           course JSON)      (knowledge base)
              (SQLite/PG)
```

- **Provider-agnostic LLM** (`api/llm.py`) — tools are authored once in Anthropic's schema and translated to the OpenAI function-calling format LiteLLM normalizes on, so the same coach runs on any provider.
- **Efficient by default** — the ~5K-token system prompt/tools/athlete-context prefix is marked for prompt caching (`cache_control`) on providers that support it (Anthropic, OpenAI, Gemini, Bedrock, Deepseek, xAI), so it's billed once per cache window instead of every turn; conversation history sent to the model is capped at `CHAT_HISTORY_WINDOW_MESSAGES` regardless of provider.
- **Personas as data, not prose** (`api/chat.py`) — the persona prompts are athlete-agnostic; the athlete's profile, HR zones, course, and fueling are injected at request time from the database knowledge base + goal + course JSON. Methodology is a swappable preset.
- **Your data lives in the DB** — the training plan (CSV) and course (JSON) are stored in `config_blobs`; goals, predictions, fueling, and the athlete knowledge base are first-class tables. Nothing personal is committed to the repo.
- **Onboarding** (`api/onboarding.py`) — a first-run wizard validates and persists everything, deriving HR zones from your max HR and week boundaries from your week-start day.
- **Plan generation** (`api/planner.py`) — from your goal + course + profile, the LLM writes the *training content* as structured weeks while the app does all the *date math*, rendering the plan CSV the engine reads. Reliable by design: dates never depend on the model.

---

## Project layout

```
trail-coach/
├── server.py            # Flask app: routes, auth, onboarding, SSE chat
├── api/
│   ├── llm.py           # provider-agnostic LLM access (LiteLLM)
│   ├── chat.py          # coach/dietitian/analyst personas + tool-calling
│   ├── db.py            # SQLite/Postgres persistence
│   ├── onboarding.py    # first-run setup: validation + persistence
│   ├── planner.py       # generate a training plan from the goal (LLM + date math)
│   ├── persona.py       # per-persona methodology config + LLM builder
│   ├── strava.py        # plan/week engine + Strava activities (optional)
│   └── garmin.py        # legacy Garmin support (optional)
├── frontend/            # installable PWA (vanilla JS, no build step)
├── examples/            # generic sample plan + course (Skyline 50K)
├── scripts/             # setup helpers (Strava OAuth, etc.)
├── Procfile             # gunicorn entrypoint
└── .env.example         # annotated configuration
```

---

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest            # unit tests: planner (date math + LLM-output parsing), db,
                  # onboarding, personas — SQLite, no network, no LLM calls
playwright install chromium   # once, for the browser checks in tests/browser
```

CI runs the suite on Python 3.11 / 3.12 ([workflow](.github/workflows/ci.yml)).

---

## Tech stack

Python · Flask · gunicorn · LiteLLM · SQLite / PostgreSQL · vanilla-JS PWA · Chart.js · Server-Sent Events for streaming chat.

---

## License

[MIT](LICENSE) © 2026 Yosi Ostroviak
