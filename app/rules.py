"""Condition evaluator and rule engine (Rule Language §1.3-1.4)."""
import unicodedata
from typing import NamedTuple

from .features import fact, is_echoed

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
NUMERIC = {"gt": int.__gt__, "gte": int.__ge__, "lt": int.__lt__, "lte": int.__le__}


class Outcome(NamedTuple):
    decision: str
    reasons: list
    matched: list
    freeze: bool
    facts: dict


def _same(a, b) -> bool:
    # type() check: True must not equal 1.
    return type(a) is type(b) and a == b


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).lower()


def leaf(op: str, actual, value) -> bool:
    if op == "is_missing":
        return actual is None
    if actual is None:
        return False
    if op in ("eq", "neq"):
        if type(actual) is not type(value):
            return False
        return (actual == value) is (op == "eq")
    if op in NUMERIC:
        if type(actual) is not int or type(value) is not int:
            return False
        return NUMERIC[op](actual, value)
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        return any(_same(actual, item) for item in value) is (op == "in")
    if op == "contains_any":
        if not isinstance(actual, str) or not isinstance(value, list):
            return False
        haystack = _fold(actual)
        return any(isinstance(item, str) and _fold(item) in haystack for item in value)
    return False


def holds(condition: dict, lookup) -> bool:
    if "all" in condition:
        return all(holds(c, lookup) for c in condition["all"])
    if "any" in condition:
        return any(holds(c, lookup) for c in condition["any"])
    if "not" in condition:
        return not holds(condition["not"], lookup)
    return leaf(condition["op"], lookup(condition["fact"]), condition.get("value"))


def fact_names(condition: dict):
    if "all" in condition or "any" in condition:
        for child in condition.get("all", condition.get("any")):
            yield from fact_names(child)
    elif "not" in condition:
        yield from fact_names(condition["not"])
    else:
        yield condition["fact"]


def combine(matched: list, default: dict) -> tuple[str, list, bool]:
    """How several matched rules become one (decision, reason_codes, freeze).

    The documents do not state this; the choice lives here so it is easy to change:
    most severe decision wins. Reasons are listed in evaluation order without repeats,
    and NONE is dropped when any other reason is present.
    """
    if not matched:
        return default["decision"], [default["reason"]], False
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons = [c for c in dict.fromkeys(r["then"]["reason"] for r in matched) if c != "NONE"] or ["NONE"]
    freeze = any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, freeze


def evaluate(ruleset: dict, event: dict, bank) -> Outcome:
    rules = sorted((r for r in ruleset["rules"] if r["enabled"]), key=lambda r: (r["priority"], r["id"]))
    cache: dict = {}

    def lookup(name):
        if name not in cache:
            cache[name] = fact(name, event, bank)
        return cache[name]

    # Every fact any enabled rule reads is reported, even after an early stop.
    facts = {name: lookup(name) for r in rules for name in fact_names(r["when"]) if is_echoed(name)}

    matched = []
    for rule in rules:
        if holds(rule["when"], lookup):
            matched.append(rule)
            if rule["stop"]:
                break
    decision, reasons, freeze = combine(matched, ruleset["default"])
    return Outcome(decision, reasons, [r["id"] for r in matched], freeze, facts)
