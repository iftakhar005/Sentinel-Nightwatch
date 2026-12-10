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

Create `.env` (it is gitignored) with at least one provider key. More providers mean more free quota.

```
GEMINI_API_KEY=...
GROQ_API_KEY=...
OPENROUTER_API_KEY=...
CEREBRAS_API_KEY=...
```

| Provider   | Key variable         | Free tier                                   | Models override     |
|------------|----------------------|---------------------------------------------|---------------------|
| puq.ai     | `PUQ_API_KEY`        | credit based                                | `PUQ_MODELS`        |
| Gemini     | `GEMINI_API_KEY`     | yes, small per-model quotas                 | `GEMINI_MODELS`     |
| Groq       | `GROQ_API_KEY`       | yes                                         | `GROQ_MODELS`       |
| OpenRouter | `OPENROUTER_API_KEY` | yes, `:free` models, small daily cap        | `OPENROUTER_MODELS` |
| Cerebras   | `CEREBRAS_API_KEY`   | trial only                                  | `CEREBRAS_MODELS`   |

GitHub Models was retired on 2026-07-30 and is not supported.

Each provider also accepts several keys, comma separated: `GEMINI_API_KEYS=k1,k2` (and `GROQ_API_KEYS`,
`OPENROUTER_API_KEYS`, `CEREBRAS_API_KEYS`). Every model on every key is tracked as its own quota. Gemini counts
quota per Google Cloud project, not per key, so two keys from one project add nothing. Check each provider's terms
before using keys from more than one account.

How a ruleset is compiled:

- One call for the whole ruleset, within a 6 second budget. The model asked first rotates between calls.
- A 429, 503 or error moves to the next one at once. After a 429 that model rests on that key for 60 seconds;
  a rejected key rests for an hour.
- Each rule is checked against the schema and against the numbers and quoted words in its own text. Only the
  rules that fail are asked again, from the next model.
- A rule nobody can compile never matches. The service answers 422 only when no rule at all could be compiled.
- Results are cached by exact rule text.

puq.ai has no default models: put their ids in `PUQ_MODELS`. A puq.ai model that passes the tests quickly is
marked `first` and asked before the free tiers. A 402 (no credits) is skipped like a 429.

After adding a key, test its models and drop the ones that get a keyword wrong:

```bash
python tools/check_compiler.py --live
```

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

None of these spend model quota. Tests have their keys removed and the provider call blocked.

```bash
python -m pytest -q                                  # unit tests and Night 0, mocked models
python tools/serve_offline.py                        # a local server with mocked models, port 8000
python tools/replay_night0.py                        # replay Night 0 against it
```

These do spend free-tier quota, so run them only when needed:

```bash
python tools/check_compiler.py --live                # confusable-keyword rules on untested models
BASE_URL=https://your-app.onrender.com python tools/replay_night0.py
```

## Deploy (Render)

New → Blueprint → pick this repository; `render.yaml` describes the service. Set the same provider keys in the
dashboard. A free instance sleeps when idle and loses its memory, so keep `/health` pinged or use a paid
instance during evaluation.

## How it works

1. `app/validation.py` checks every request with strict Pydantic models and the spec's error codes.
2. `app/sessions.py` orders events by `seq` per night, waits out gaps and replays duplicates.
3. `app/compiler.py` turns each ruleset into JSON conditions, using the model pool in `app/providers.py`.
4. `app/rules.py` and `app/features.py` evaluate those conditions with deterministic code.
5. `app/bank.py` runs the money pipeline: freezes, holds, analyst verdicts and capacity.

The LLM only translates English into rules. It never decides a transaction.

One behaviour the documents do not state: when several rules match, the most severe decision wins
(DECLINE > HOLD > APPROVE) and `reason_codes` lists each matched rule's reason in order. See `combine()` in
`app/rules.py`.

## Tech stack

Python 3.12, FastAPI, Pydantic v2, Uvicorn, httpx, pytest, Docker, GitHub Actions, Render, Gemini / Groq / OpenRouter / Cerebras APIs.

## AI tools used

- **Claude** and **Claude Code** (Anthropic) for design, implementation and tests.
- **Free-tier LLM APIs** at runtime (Gemini, and Groq, OpenRouter or Cerebras when keys are set), to compile
  English rules.

## Credits

Problem statement, rule language and the Night 0 practice file: Department of CSE, RUET (CSE Fest 2K27).
