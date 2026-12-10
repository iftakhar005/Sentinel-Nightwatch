"""English ruleset -> compiled rules, with one LLM call per ruleset (Gemini, optional OpenAI fallback)."""
import asyncio
import json
import logging
import os
import re
import time
from functools import partial

import httpx

from .prompt import SYSTEM, user_message

log = logging.getLogger("nightwatch")

BUDGET_S = 6.0  # whole compile, inside the grader's 8 s
HEDGE_S = 3.0  # start the next attempt if the running one is still silent
# Tried in order; a busy or out-of-quota model is skipped for a while.
GEMINI_MODELS = "gemini-3.6-flash,gemini-3.5-flash,gemini-3.8-flash,gemini-flash-lite-latest"
COOLDOWN_S = {429: 60, 404: 3600, 503: 15}
OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}

_cache: dict[str, dict] = {}  # exact rule text -> {when, then, stop}
_resting: dict[str, float] = {}  # model -> monotonic time until which it goes to the back of the queue


class CompileError(Exception):
    pass


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=BUDGET_S)


async def _gemini(model: str, texts: list[str]) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    config = {"temperature": 0, "responseMimeType": "application/json"}
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": user_message(texts)}]}],
        "generationConfig": config,
    }
    headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"]}
    level = os.environ.get("GEMINI_THINKING", "minimal")
    async with _client() as client:
        # Not every model accepts every level: step up, then leave it out.
        for choice in dict.fromkeys((level, "low", "") if level else ("",)):
            config.pop("thinkingConfig", None)
            if choice:
                config["thinkingConfig"] = {"thinkingLevel": choice}
            response = await client.post(url, json=payload, headers=headers)
            if response.status_code != 400:
                break
    response.raise_for_status()
    parts = response.json()["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


async def _openai(texts: list[str]) -> str:
    payload = {
        "model": os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_message(texts)}],
    }
    async with _client() as client:
        response = await client.post("https://api.openai.com/v1/chat/completions", json=payload,
                                     headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"})
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def _condition(node, depth=0) -> dict:
    if not isinstance(node, dict) or depth > 8:
        raise ValueError("bad condition")
    if node.get("fact") in ("all", "any", "not"):  # a common model slip: the group written as a leaf
        node = {node["fact"]: node.get("value")}
    for key in ("all", "any"):
        if key in node:
            if not isinstance(node[key], list):
                raise ValueError("group must be a list")
            return {key: [_condition(child, depth + 1) for child in node[key]]}
    if "not" in node:
        return {"not": _condition(node["not"], depth + 1)}
    fact, op, value = node.get("fact"), node.get("op"), node.get("value")
    if not isinstance(fact, str) or op not in OPERATORS:
        raise ValueError("bad leaf")
    if op in ("in", "not_in", "contains_any") and not isinstance(value, list):
        raise ValueError(f"{op} needs a list")
    if type(value) is float and value.is_integer():
        value = int(value)  # every number in a ruleset is whole
    return {"fact": fact, "op": op, "value": value}


def parse_output(output: str, count: int) -> list[dict]:
    """Validate the model's JSON; raise on anything that is not a complete, well-formed answer."""
    by_n = {}
    for rule in json.loads(output)["rules"]:
        then, stop = rule["then"], rule["stop"]
        freeze = then.get("freeze", False)
        if then["decision"] not in DECISIONS or then["reason"] not in REASONS:
            raise ValueError("bad outcome")
        if type(freeze) is not bool or type(stop) is not bool or (freeze and then["decision"] != "DECLINE"):
            raise ValueError("bad freeze/stop")
        by_n[rule["n"]] = {
            "when": _condition(rule["when"]),
            "then": {"decision": then["decision"], "reason": then["reason"], "freeze": freeze},
            "stop": stop,
        }
    return [by_n[n] for n in range(count)]


def _providers() -> list[tuple[str, object]]:
    """(name, call) pairs in the order to try them."""
    providers = []
    if os.environ.get("GEMINI_API_KEY"):
        models = [m.strip() for m in os.environ.get("GEMINI_MODEL", GEMINI_MODELS).split(",") if m.strip()]
        providers = [(model, partial(_gemini, model)) for model in models]
    now = time.monotonic()
    providers.sort(key=lambda p: _resting.get(p[0], 0) > now)  # stable: rested models first
    if os.environ.get("OPENAI_API_KEY"):
        providers.insert(1, ("openai", _openai))
    return providers


def says_freeze(text: str) -> bool:
    """The desk always uses the word itself (§1.7). Quoted values are data, so they don't count."""
    return re.search(r"\b(freez|froz)", re.sub(r'"[^"]*"', "", text).lower()) is not None


async def _attempt(name, call, texts):
    try:
        result = parse_output(await call(texts), len(texts))
        for rule, text in zip(result, texts):
            rule["then"]["freeze"] = rule["then"]["decision"] == "DECLINE" and says_freeze(text)
        log.info("compiled %d rules with %s", len(texts), name)
        return result
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status in COOLDOWN_S:
            _resting[name] = time.monotonic() + COOLDOWN_S[status]
        log.warning("compile attempt on %s failed: %s %s", name, type(error).__name__, status or error)
        raise


async def _translate(texts: list[str]) -> list[dict]:
    """First valid answer wins. Failures move to the next model until the caller's budget runs out."""
    providers = _providers()
    if not providers:
        raise CompileError("no GEMINI_API_KEY or OPENAI_API_KEY set")
    tasks: set = set()
    started = 0

    def start_next():
        nonlocal started
        for _ in providers:  # skip models that are resting, unless all of them are
            name, call = providers[started % len(providers)]
            started += 1
            if _resting.get(name, 0) <= time.monotonic():
                break
        tasks.add(asyncio.create_task(_attempt(name, call, texts)))

    try:
        start_next()
        while True:
            done, tasks = await asyncio.wait(tasks, timeout=HEDGE_S, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is None:
                    return task.result()
            if not done and len(tasks) < 2:
                start_next()  # hedge a slow call
            elif done:
                if started >= len(providers):
                    await asyncio.sleep(0.5)  # every model has had a turn: breathe before going round again
                start_next()
    finally:
        for task in tasks:
            task.cancel()


async def compile_ruleset(ruleset: dict) -> dict:
    enabled = [r for r in ruleset["rules"] if r["enabled"]]  # disabled rules are never compiled
    missing = list(dict.fromkeys(r["text"] for r in enabled if r["text"] not in _cache))
    if missing:
        try:
            compiled = await asyncio.wait_for(_translate(missing), BUDGET_S)
        except TimeoutError:
            log.warning("compile timed out for ruleset %s", ruleset.get("version"))
            raise CompileError("timeout")
        _cache.update(zip(missing, compiled))
        log.info("compiled ruleset %s: %s", ruleset.get("version"), json.dumps(compiled, ensure_ascii=False))
    return {
        "default": ruleset["default"],
        "rules": [{"id": r["id"], "priority": r["priority"], "enabled": True, **_cache[r["text"]]}
                  for r in enabled],
    }
