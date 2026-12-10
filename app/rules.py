"""Rule evaluation (stub: default decision only; the evaluator replaces this)."""
from typing import NamedTuple


class Outcome(NamedTuple):
    decision: str
    reasons: list
    matched: list
    freeze: bool
    facts: dict


def evaluate(ruleset: dict, event: dict, bank) -> Outcome:
    default = ruleset["default"]
    return Outcome(default["decision"], [default["reason"]], [], False, {})
