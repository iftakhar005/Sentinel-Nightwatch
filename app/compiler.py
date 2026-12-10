"""English ruleset -> compiled rules, with one LLM call per ruleset (Gemini, optional OpenAI fallback)."""
import asyncio
import json
import logging
import os

import httpx

from .prompt import SYSTEM, user_message

log = logging.getLogger("nightwatch")

BUDGET_S = 6.0  # whole compile, inside the grader's 8 s
HEDGE_S = 3.0  # start the second attempt if the first is still silent
OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}

_cache: dict[str, dict] = {}  # exact rule text -> {when, then, stop}


class CompileError(Exception):
    pass


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=BUDGET_S)


async def _gemini(texts: list[str]) -> str:
    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    config = {"temperature": 0, "responseMimeType": "application/json"}
    level = os.environ.get("GEMINI_THINKING", "low")
    if level:
        config["thinkingConfig"] = {"thinkingLevel": level}
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": user_message(texts)}]}],
        "generationConfig": config,
    }
    async with _client() as client:
        response = await client.post(url, json=payload, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
        if response.status_code == 400 and "thinkingConfig" in config:  # model without thinking levels
            del config["thinkingConfig"]
            response = await client.post(url, json=payload,
                                         headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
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


async def _attempt(provider, texts):
    return parse_output(await provider(texts), len(texts))


async def _translate(texts: list[str]) -> list[dict]:
    providers = []
    if os.environ.get("GEMINI_API_KEY"):
        providers.append(_gemini)
    if os.environ.get("OPENAI_API_KEY"):
        providers.append(_openai)
    if not providers:
        raise CompileError("no GEMINI_API_KEY or OPENAI_API_KEY set")
    queue = [providers[0], providers[-1]]  # one retry: the fallback provider if there is one

    tasks = {asyncio.create_task(_attempt(queue.pop(0), texts))}
    try:
        while tasks:
            done, tasks = await asyncio.wait(tasks, timeout=HEDGE_S if queue else None,
                                             return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is None:
                    return task.result()
                error = task.exception()
                status = getattr(getattr(error, "response", None), "status_code", "")
                log.warning("compile attempt failed: %s %s", type(error).__name__, status)
            if queue:
                tasks.add(asyncio.create_task(_attempt(queue.pop(0), texts)))
        raise CompileError("both attempts failed")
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
