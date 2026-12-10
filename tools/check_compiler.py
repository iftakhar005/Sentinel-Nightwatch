#!/usr/bin/env python3
"""Compile unseen desk-style rules with the real model and compare with hand-written answers.

    python tools/check_compiler.py        # needs GEMINI_API_KEY (reads .env if present)

Compared by meaning: order inside all/any is ignored, a one-item group equals its item, and every
name outside the keyword table is the same "missing" fact.
"""
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

import app.compiler as compiler  # noqa: E402
from app.features import BUILTINS, EVENT_FIELDS, FEATURES  # noqa: E402

KNOWN = set(FEATURES) | set(BUILTINS) | EVENT_FIELDS

load_dotenv(ROOT / ".env")


def L(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def ALL(*c):
    return {"all": list(c)}


def ANY(*c):
    return {"any": list(c)}


def NOT(c):
    return {"not": c}


def R(when, decision, reason, stop, freeze=False):
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


OUT4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"

CASES = [
    ("Hold it for the analysts as mule activity and keep checking the rest, if at least 3 different accounts, "
     "counting this one, have sent transfers to the same payee account in the 60 minutes before this event.",
     R(L("f.senders_to_cp_60m", "gte", 3), "HOLD", "MULE_ACTIVITY", False)),
    ("When more than 2 different accounts other than counting the present event have made transfers to this payee "
     "account in the past 60 minutes, not including this one, decline it as mule activity and don't check any "
     "further rules.",
     R(L("f.payers_60m", "gt", 2), "DECLINE", "MULE_ACTIVITY", True)),
    (f"If the money sent out of this account by {OUT4} in the 30 minutes before this event, this one included, "
     "adds up to 90000 Taka or more, hold it as an account takeover and keep checking the rest.",
     R(L("f.out_sum_30m_inc", "gte", 90000), "HOLD", "ACCOUNT_TAKEOVER", False)),
    (f"If the {OUT4} from this account in the 30 minutes before this one, not counting this one, add up to more "
     "than 40000 Taka, approve it with no fraud reason and don't check any further rules.",
     R(L("f.out_sum_30m", "gt", 40000), "APPROVE", "NONE", True)),
    ("Decline it as card testing, freeze the account and don't check any further rules when both of these hold: "
     "the same card has had 3 or more card payments of 100 Taka or less in the 10 minutes before this one, and "
     "the amount is at least 5000.",
     R(ALL(L("f.small_card_10m", "gte", 3), L("event.amount", "gte", 5000)), "DECLINE", "CARD_TESTING", True, True)),
    ("It is not the case that the location of this event is the customer's home, or so the check goes: if it is "
     "not the case that the event was made at the customer's home, and the Dhaka clock hour is 4 or less, hold it "
     "as a social engineering scam and keep checking the rest.",
     None),
    ("If the elderly customer segment applies, the rail is one of RTGS or BEFTN, and the memo contains any of "
     "these, ignoring case: \"lottery\", \"পুরস্কার\", then hold it for the analysts as a social engineering "
     "scam, and keep checking the rest.",
     R(ALL(L("event.customer.segment", "eq", "ELDERLY"), L("event.rail", "in", ["RTGS", "BEFTN"]),
           L("event.memo", "contains_any", ["lottery", "পুরস্কার"])), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("As a dormant reactivation, decline it and keep checking the rest, whenever the customer was last active 180 "
     "or more days before tonight and it is not the case that either the merchant's country is one of these: "
     "\"BD\" or the entry mode is POS.",
     R(ALL(L("event.customer.last_active_days", "gte", 180),
           NOT(ANY(L("event.merchant.country", "in", ["BD"]), L("event.entry_mode", "eq", "POS")))),
       "DECLINE", "DORMANT_REACTIVATION", False)),
    ("If the customer's risk score from the bank's scoring model is 80 or more, decline it as an account "
     "takeover and keep checking the rest.",
     R(L("unknown.*", "gte", 80), "DECLINE", "ACCOUNT_TAKEOVER", False)),
    ("If the customer has failed to log in 2 or more times in the 50 minutes before this event, hold it as an "
     "account takeover and keep checking the rest.",
     R(L("unknown.*", "gte", 2), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If whether the payee is new equals the number 1, decline it as mule activity and keep checking the rest.",
     R(L("counterparty.is_new", "eq", 1), "DECLINE", "MULE_ACTIVITY", False)),
    ("Hold it with no fraud reason and keep checking the rest if the memo of the latest earlier transfer or MFS "
     "cash-out from this account is missing or null, and the number of MFS cash-outs by the same customer in the "
     "60 minutes before this one is more than 1.",
     R(ALL(L("f.last_out_memo", "is_missing"), L("f.cash_count_60m", "gt", 1)), "HOLD", "NONE", False)),
    ("Approve it with no fraud reason and don't check any further rules if the biller category is none of these: "
     "\"GAS\", \"Water Supply\", or the amount as a percentage of the customer's average monthly outgoing amount "
     "is less than 25.",
     R(ANY(L("event.biller_category", "not_in", ["GAS", "Water Supply"]),
           L("txn.amount_pct_of_monthly_avg", "lt", 25)), "APPROVE", "NONE", True)),
    ("Any one of these is enough to hold it as an account takeover and keep checking the rest: the device used "
     "has had 2 or more failed logins in the 30 minutes before this one; at least 2 different customers have "
     "logged in or made transfers on this device in the 60 minutes before this one; or the password was last "
     "reset by \"CALL_CENTER\".",
     R(ANY(L("f.dev_fail_30m", "gte", 2), L("f.dev_people_60m", "gte", 2),
           L("f.last_reset_method", "eq", "CALL_CENTER")), "HOLD", "ACCOUNT_TAKEOVER", False)),
]
CASES = [c for c in CASES if c[1] is not None]


def normal(node):
    if isinstance(node, dict):
        for key in ("all", "any"):
            if key in node and len(node[key]) == 1:
                return normal(node[key][0])
        if "fact" in node and node["fact"] not in KNOWN:
            node = {**node, "fact": "unknown.*"}
        return {k: (sorted((normal(c) for c in v), key=lambda c: json.dumps(c, sort_keys=True))
                    if k in ("all", "any") else normal(v)) for k, v in node.items()}
    return node


def same(a, b):
    return json.dumps(normal(a), sort_keys=True) == json.dumps(normal(b), sort_keys=True)


async def main():
    logging.basicConfig(level=logging.WARNING, format="  %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    size = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    wrong = 0
    for start in range(0, len(CASES), size):
        batch = CASES[start:start + size]
        rules = [{"id": f"r{i}", "priority": i, "enabled": True, "text": text} for i, (text, _) in enumerate(batch)]
        began = time.monotonic()
        try:
            compiled = await compiler.compile_ruleset(
                {"version": "check", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules})
        except compiler.CompileError as error:
            wrong += len(batch)
            print(f"rules {start}-{start + len(batch) - 1}: COMPILATION FAILED ({error}) "
                  f"after {time.monotonic() - began:.1f}s")
            continue
        print(f"rules {start}-{start + len(batch) - 1}: compiled in {time.monotonic() - began:.1f}s")
        for offset, ((text, expected), rule) in enumerate(zip(batch, compiled["rules"])):
            got = {k: rule[k] for k in ("when", "then", "stop")}
            if not same(got, expected):
                wrong += 1
                print(f"  MISMATCH rule {start + offset}: {text}\n    expected {json.dumps(expected, ensure_ascii=False)}"
                      f"\n    got      {json.dumps(got, ensure_ascii=False)}")
    print(f"\n{len(CASES) - wrong}/{len(CASES)} rules compiled correctly")
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    asyncio.run(main())
