"""English ruleset -> compiled rules.

One call compiles up to 6 rules; a longer ruleset is split into calls made side by side, because one call for
15 rules does not finish in time. Rules that come back wrong are asked again, alone, from the next model.
A rule nobody could compile never matches; 422 happens only when not a single rule could be compiled.
"""
import asyncio
import itertools
import json
import logging
import time

from . import providers, sanity

log = logging.getLogger("nightwatch")

BUDGET_S = 6.0  # whole compile, inside the grader's 8 s
CHUNK = 6  # most rules per call: 15 in one call took 6-8 s, 1 rule about 2 s
HEDGE_S = 3.5  # a call still silent after this gets company
MAX_ANSWERS = 4  # stop re-asking about a stubborn rule: each answer costs quota
OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
# What an error says is unusable, and for how long.
COOLDOWN_S = {429: 60, 400: 3600, 503: 15, 404: 3600, 401: 3600, 402: 3600, 403: 3600}
SCOPE = {429: "slot", 400: "slot", 503: "name", 404: "name", 401: "key_id", 402: "key_id", 403: "key_id"}
NEVER = {"when": {"any": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}

_cache: dict[str, dict] = {}  # exact rule text -> {when, then, stop}
_resting: dict[str, float] = {}  # slot, model or key -> monotonic time its cooldown ends
_turn = itertools.count()  # rotates which model is asked first


class CompileError(Exception):
    pass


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


def check_rule(raw: dict, text: str) -> dict:
    """Schema plus number/quote sanity. Freeze and stop come from the rule's own words."""
    then = raw["then"]
    decision, reason = then["decision"], then["reason"]
    if decision not in DECISIONS or reason not in REASONS:
        raise ValueError("bad outcome")
    stop = sanity.said_stop(text)
    if stop is None:
        stop = raw["stop"]
    if type(stop) is not bool:
        raise ValueError("bad stop")
    when = _condition(raw["when"])
    wrong = sanity.problem(text, when)
    if wrong:
        raise ValueError(wrong)
    freeze = decision == "DECLINE" and sanity.says_freeze(text)
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


def parse_output(output: str, texts: list[str]) -> list[dict | None]:
    """One compiled rule per text, None where the model's answer cannot be used."""
    try:
        body = output[output.index("{"):output.rindex("}") + 1]  # tolerates code fences
        by_n = {int(rule["n"]): rule for rule in json.loads(body)["rules"]}
    except (ValueError, KeyError, TypeError):
        return [None] * len(texts)
    results = []
    for n, text in enumerate(texts):
        try:
            results.append(check_rule(by_n[n], text))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            log.warning("rule rejected (%s): %s", error, text)
            results.append(None)
    return results


def resting(entry: providers.Entry) -> bool:
    now = time.monotonic()
    return any(_resting.get(what, 0) > now for what in (entry.slot, entry.name, entry.key_id))


def candidates() -> list[providers.Entry]:
    """The pool, starting one further along each time; backups after it; anything in cooldown last.

    A "backup" verdict marks a model that is too slow, or not yet tested, to be asked first.
    """
    entries = providers.pool()
    if not entries:
        return []
    verdicts = providers.verdicts()
    backups = [e for e in entries if verdicts.get(e.name) == "backup"]
    entries = [e for e in entries if e not in backups]
    start = next(_turn) % max(len(entries), 1)
    entries = entries[start:] + entries[:start] + backups
    return sorted(entries, key=resting)  # stable sort


async def _attempt(entry, texts) -> list[dict | None] | None:
    """One rule or None per text; None for the whole call if the model never answered."""
    began = time.monotonic()
    try:
        output = await providers.call(entry, texts)
    except Exception as error:  # 429, 503, timeout, bad shape: the next one gets it
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status in COOLDOWN_S:
            _resting[getattr(entry, SCOPE[status])] = time.monotonic() + COOLDOWN_S[status]
        log.warning("%s failed: %s %s", entry.slot, type(error).__name__, status or "")
        return None
    results = parse_output(output, texts)
    log.info("%s compiled %d/%d rules in %.1fs", entry.slot,
             sum(r is not None for r in results), len(texts), time.monotonic() - began)
    return results


async def _translate(texts: list[str]) -> dict[str, dict]:
    """As many of the texts as the pool can compile within the budget."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BUDGET_S
    queue = candidates()
    found: dict[str, dict] = {}
    running: dict = {}  # task -> the texts it was asked for
    answers = 0

    def ask_next():
        wanted = [t for t in texts if t not in found]
        # Skip what started resting since the queue was made (another batch may have been told 429).
        entry = queue.pop(next((i for i, e in enumerate(queue) if not resting(e)), 0))
        running[asyncio.create_task(_attempt(entry, wanted))] = wanted

    try:
        while len(found) < len(texts):
            if not running:
                if not queue:
                    break
                ask_next()  # immediately: no sleeping between providers
            left = deadline - loop.time()
            if left <= 0:
                break
            may_hedge = bool(queue) and len(running) < 2
            done, _ = await asyncio.wait(running, timeout=min(left, HEDGE_S) if may_hedge else left,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done and may_hedge and deadline - loop.time() > 0:
                ask_next()
            for task in done:
                wanted, results = running.pop(task), task.result()
                if results is None:
                    continue
                answers += 1
                for text, rule in zip(wanted, results):
                    if rule is not None:
                        found.setdefault(text, rule)
            if answers >= MAX_ANSWERS:
                queue.clear()
    finally:
        for task in running:
            task.cancel()
    return found


async def compile_ruleset(ruleset: dict) -> dict:
    enabled = [r for r in ruleset["rules"] if r["enabled"]]  # disabled rules are never compiled
    missing = list(dict.fromkeys(r["text"] for r in enabled if r["text"] not in _cache))
    if missing:
        calls = -(-len(missing) // CHUNK)
        found = {}
        for part in await asyncio.gather(*(_translate(missing[i::calls]) for i in range(calls))):
            found.update(part)
        _cache.update(found)
        if found:
            log.info("compiled ruleset %s: %s", ruleset.get("version"), json.dumps(found, ensure_ascii=False))
    failed = [r["id"] for r in enabled if r["text"] not in _cache]
    if failed:
        if len(failed) == len(enabled):
            raise CompileError("every provider failed")
        log.error("ruleset %s: rules %s could not be compiled and will never match", ruleset.get("version"), failed)
    return {
        "default": ruleset["default"],
        "rules": [{"id": r["id"], "priority": r["priority"], "enabled": True, **_cache.get(r["text"], NEVER)}
                  for r in enabled],
    }
