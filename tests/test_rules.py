import pytest

from app.bank import Bank
from app.features import FEATURES
from app.rules import combine, evaluate, holds, leaf
from tests.helpers import CUSTOMER, event, transfer
from tests.p03_rules import ATO_02, ATO_03

DEFAULT = {"decision": "APPROVE", "reason": "NONE"}


@pytest.mark.parametrize("op,actual,value,expected", [
    ("eq", True, 1, False), ("eq", 1, True, False), ("neq", True, 1, False), ("neq", "a", "b", True),
    ("eq", "A", "a", False), ("gt", True, 0, False), ("gt", "5", 1, False), ("gte", 5, 5, True),
    ("in", 1, [True], False), ("in", "x", [], False), ("not_in", "x", [], True), ("not_in", None, ["a"], False),
    ("neq", None, "a", False), ("is_missing", None, None, True), ("is_missing", "", None, False),
    ("contains_any", "Send CASH now", ["cash"], True), ("contains_any", "টাকা পাঠাও", ["টাকা"], True),
    ("contains_any", "abc", [], False), ("contains_any", "abc", [""], True), ("contains_any", 5, ["5"], False),
])
def test_leaf(op, actual, value, expected):
    assert leaf(op, actual, value) is expected


def test_groups():
    lookup = {}.get
    assert holds({"all": []}, lookup) and not holds({"any": []}, lookup)
    assert holds({"not": {"fact": "x", "op": "neq", "value": 1}}, lookup)


def make_bank(history=()):
    bank = Bank({"accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 80000}],
                 "hold_capacity_per_hour": 5, "rules": {"default": DEFAULT}})
    bank.history = list(history)
    return bank


def sim_swap(minute):
    return event("s", minute, "SIM_SWAP", customer=CUSTOMER)


def failed_login(minute):
    return event("s", minute, "LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=False)


def test_r2_rules():
    ruleset = {"default": DEFAULT, "rules": [ATO_03, ATO_02]}
    bank = make_bank([failed_login(1), failed_login(2), sim_swap(5)])
    outcome = evaluate(ruleset, transfer("s", 20, 15000), bank)
    assert (outcome.decision, outcome.matched, outcome.freeze) == ("HOLD", ["R-ATO-03"], False)
    assert outcome.facts == {"f.mins_since_sim_swap": 15, "counterparty.is_new": True,
                             "f.out_count_10m": 0, "f.failed_logins_45m": 2}
    # 50000 or more: the stop rule fires first, and the later rule's facts are still reported.
    outcome = evaluate(ruleset, transfer("s", 20, 50000), bank)
    assert (outcome.decision, outcome.matched, outcome.freeze) == ("DECLINE", ["R-ATO-02"], True)
    assert outcome.facts["f.failed_logins_45m"] == 2


def test_window_is_inclusive_and_current_counts_only_where_said():
    history = [transfer("s", 5, 100, payee="X-9")]
    bank = make_bank(history)
    now = transfer("s", 15, 200, payee="X-9")
    value = lambda name: evaluate(
        {"default": DEFAULT, "rules": [{"id": "r", "priority": 1, "enabled": True, "stop": False,
                                        "when": {"fact": name, "op": "gt", "value": 0},
                                        "then": {**DEFAULT, "freeze": False}}]}, now, bank).facts[name]
    assert value("f.out_count_10m") == 1
    assert value("f.out_sum_30m") == 100
    assert value("f.out_sum_30m_inc") == 300
    assert value("f.payers_60m") == 1
    assert value("f.tr_max_60m") == 100
    assert value("f.mins_since_out") == 10
    assert value("f.card_max_30m") is None  # a transfer has no card


def test_every_table_feature_is_defined():
    assert len(FEATURES) == 49


def test_combine():
    rule = lambda decision, reason, freeze=False: {"then": {"decision": decision, "reason": reason, "freeze": freeze}}
    matched = [rule("HOLD", "MULE_ACTIVITY"), rule("DECLINE", "CARD_TESTING", True), rule("APPROVE", "NONE")]
    assert combine(matched, DEFAULT) == ("DECLINE", ["MULE_ACTIVITY", "CARD_TESTING"], True)
    matched = [rule("HOLD", "NONE"), rule("HOLD", "CARD_TESTING"), rule("HOLD", "MULE_ACTIVITY"),
               rule("HOLD", "CARD_TESTING")]
    assert combine(matched, DEFAULT) == ("HOLD", ["CARD_TESTING", "MULE_ACTIVITY"], False)
    assert combine([rule("APPROVE", "NONE"), rule("HOLD", "NONE")], DEFAULT) == ("HOLD", ["NONE"], False)
    assert combine([], DEFAULT) == ("APPROVE", ["NONE"], False)
