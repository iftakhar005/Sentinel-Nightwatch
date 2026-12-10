"""Canned model replies for the practice night: no key, no network, no quota."""
import json

from tests.p03_rules import BY_VERSION
from tools.replay_night0 import DEFAULT_FILE


def _answers() -> dict:
    answers = {}
    for delivery in json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))["deliveries"]:
        event = delivery["event"]
        ruleset = event.get("rules") or event.get("config", {}).get("rules")
        if ruleset:
            compiled = {rule["id"]: rule for rule in BY_VERSION[ruleset["version"]]}
            for rule in ruleset["rules"]:
                answers[rule["text"]] = compiled[rule["id"]]
    return answers


ANSWERS = _answers()  # exact rule text -> compiled rule


async def mock_call(entry, texts, timeout=6.0) -> str:
    """Stands in for providers.call. Rules it does not know are left out, as a failing model would."""
    return json.dumps({"rules": [{"n": n, **{k: ANSWERS[t][k] for k in ("when", "then", "stop")}}
                                 for n, t in enumerate(texts) if t in ANSWERS]})
