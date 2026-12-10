# Sentinel-Nightwatch

A **Night Watch** rule engine for the Byte City Bank challenge (RUET CSE Fest 2K27 AI Hackathon). It takes one
banking event per request, applies fraud rules that the risk desk writes in plain English, and keeps every balance
correct while events arrive late, twice, out of order or not at all.

| Method | Path      | Purpose                          |
|--------|-----------|----------------------------------|
| GET    | `/health` | `{"status":"ok"}` (HEAD works too) |
| POST   | `/decide` | One event in, one decision out   |

## Setup and run

Python 3.12.

```bash
pip install -r requirements-dev.txt
```

Create a `.env` file (it is gitignored) with these variables. Each takes one key, or several separated by commas;
at least one key is needed to compile rules.

```
GEMINI_API_KEY=
GROQ_API_KEY=
```

Run locally:

```bash
uvicorn app.main:app --env-file .env --port 8000 --workers 1
```

Or with Docker:

```bash
docker build -t nightwatch .
docker run --rm -p 8000:8000 --env-file .env nightwatch
```

All state is in memory, so run exactly one process and one instance.

## Tests

These use mocked models and spend no model quota:

```bash
python -m pytest -q                  # unit tests, feature audit and the Night 0 practice night
python tools/serve_offline.py        # a local server with mocked models on port 8000, then:
python tools/replay_night0.py        # replay Night 0 against it
python tools/stress_live.py          # three nights at once; set BASE_URL to aim elsewhere
```

`python tools/check_compiler.py --live` calls the real models, to check they keep similar keywords apart.

## Architecture

```
POST /decide
  1. gatekeeper      validation.py, sessions.py     validate, order by seq, replay duplicates, wait out gaps
  2. LLM compiler    compiler.py, providers.py,     English ruleset -> JSON conditions, only when a ruleset arrives
                     prompt.py, sanity.py
  3. feature engine  features.py                    facts and features from the night's history
  4. rule engine     rules.py                       evaluate conditions, combine the matched rules
  5. ledger          bank.py                        balances, holds, freezes, analyst verdicts, hold capacity
```

The LLM only translates English into rules. It never decides a transaction; everything after step 2 is
deterministic code. The ledger declines frozen or underfunded money-out events before any rule is evaluated.

The compiler sends up to 6 rules in one call (longer rulesets are split into parallel calls) within a 6 second
budget, moves to the next key or model on an error, checks each rule against the numbers and quoted words of its
text, and caches results by exact rule text. A rule nobody can compile never matches; the answer is 422 only when
no rule at all could be compiled.

## Assumptions where the specification is silent

- **Several rules match:** the most severe decision wins (DECLINE > HOLD > APPROVE). `reason_codes` lists the
  matched rules' reasons in evaluation order without repeats, and drops `NONE` when another reason is present.
- **Gap timer:** the 1500 ms starts when a later event arrives and has to wait (the longest-waiting one), not
  from any timestamp in the events.
- **Duplicates:** `received_at` is ignored when comparing payloads, so a copy that differs only there is the same
  event.
- **`f.dev_big_60m`:** it is defined over transfers and MFS cash-outs by device, but cash-outs carry no
  `device_id`, so only transfers can count.
- **`LEGIT` then `FRAUD` on the same transfer:** the second verdict moves no money, but the payee is still marked
  as a confirmed fraudster.

## Tech stack

Python 3.12, FastAPI, Pydantic v2, Uvicorn, httpx, pytest, Docker, GitHub Actions.

## AI tools used

- **Claude** for planning.
- **Claude Code** for coding.
- **Gemini** and **Groq** models at runtime, to compile the English rules.

## Deployment

Deployed on Render (Docker, free tier) via render.yaml

## Credits

- Problem statement, rule language and the Night 0 practice file: Department of CSE, RUET (CSE Fest 2K27).
- Open-source libraries: [FastAPI](https://fastapi.tiangolo.com), [Pydantic](https://docs.pydantic.dev),
  [Uvicorn](https://www.uvicorn.org), [HTTPX](https://www.python-httpx.org), [pytest](https://pytest.org) and
  [python-dotenv](https://github.com/theskumar/python-dotenv).
- Hosting and CI: [Render](https://render.com) and GitHub Actions.
