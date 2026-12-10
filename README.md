# Sentinel-Nightwatch

A real-time fraud rule engine for the Byte City Bank "Night Watch" challenge (RUET CSE Fest 2K27 AI Hackathon).
It takes one banking event per request, applies rules that the risk desk writes in plain English, and keeps
every balance correct while events arrive late, twice, out of order or not at all.

## Endpoints

| Method | Path      | Purpose                                      |
|--------|-----------|----------------------------------------------|
| GET    | `/health` | `{"status":"ok"}`                            |
| POST   | `/decide` | One event in, one decision out (spec §7-§8)  |

## Setup

Python 3.12.

```bash
pip install -r requirements-dev.txt
```

Create `.env` (it is gitignored):

```
GEMINI_API_KEY=your-key
```

| Variable          | Needed | Default            | Meaning                               |
|-------------------|--------|--------------------|---------------------------------------|
| `GEMINI_API_KEY`  | yes    |                    | Compiles the English rules            |
| `GEMINI_MODEL`    | no     | see below          | Comma-separated models, tried in order |
| `GEMINI_THINKING` | no     | `minimal`          | Thinking level; empty to omit         |
| `OPENAI_API_KEY`  | no     |                    | Tried second, after the first model   |
| `OPENAI_MODEL`    | no     | `gpt-4.1-mini`     | Fallback model                        |

Default model order: `gemini-3.6-flash`, `gemini-3.5-flash`, `gemini-3.8-flash`, `gemini-flash-lite-latest`.
A model that is busy or out of quota is skipped for a while, all inside one 6 second budget.

**Use a key with billing enabled.** A free-tier Gemini key runs out of quota within minutes of testing, and a
ruleset that cannot be compiled is answered with 422.

## Run

```bash
uvicorn app.main:app --env-file .env --port 8000 --workers 1
```

Or with Docker:

```bash
docker build -t nightwatch .
docker run --rm -p 8000:8000 --env-file .env nightwatch
```

All state is in memory, so run **exactly one process and one instance**.

## Test

```bash
python -m pytest -q                                  # no API key needed
python tools/replay_night0.py                        # live replay against localhost:8000
python tools/check_compiler.py                       # unseen rules against the real model
BASE_URL=https://your-app.onrender.com python tools/replay_night0.py
```

## Deploy (Render)

New → Blueprint → pick this repository; `render.yaml` describes the service. Set `GEMINI_API_KEY` in the
dashboard. A free instance sleeps when idle and loses its memory, so keep `/health` pinged or use a paid
instance during evaluation.

## How it works

1. `app/validation.py` checks every request with strict Pydantic models and the spec's error codes.
2. `app/sessions.py` orders events by `seq` per night, waits out gaps and replays duplicates.
3. `app/compiler.py` turns each ruleset into JSON conditions with one LLM call, cached by rule text.
4. `app/rules.py` and `app/features.py` evaluate those conditions with deterministic code.
5. `app/bank.py` runs the money pipeline: freezes, holds, analyst verdicts and capacity.

The LLM only translates English into rules. It never decides a transaction.

One behaviour the documents do not state: when several rules match, the most severe decision wins
(DECLINE > HOLD > APPROVE) and `reason_codes` lists each matched rule's reason in order. See `combine()` in
`app/rules.py`.

## Tech stack

Python 3.12, FastAPI, Pydantic v2, Uvicorn, httpx, pytest, Docker, GitHub Actions, Render, Google Gemini API.

## AI tools used

- **Claude** and **Claude Code** (Anthropic) for design, implementation and tests.
- **Google Gemini API** at runtime, to compile English rules.

## Credits

Problem statement, rule language and the Night 0 practice file: Department of CSE, RUET (CSE Fest 2K27).
