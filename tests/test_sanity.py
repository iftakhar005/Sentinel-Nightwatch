"""The words around a number fix its operator, and a stated window fixes the feature (§1.7)."""
import json

import pytest

from app import compiler, sanity
from app.prompt import EXAMPLE_ANSWER, EXAMPLE_TEXTS
from tests.rule_cases import CONFUSABLE, DESK, MORE


def leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


@pytest.mark.parametrize("phrase,op", [
    ("is 500 Taka or more", "gte"), ("is at least 500", "gte"), ("is 500 Taka or less", "lte"),
    ("is no more than 500", "lte"), ("is more than 500", "gt"), ("is less than 500", "lt"), ("is 500 or more", "gte"),
])
def test_only_the_operator_the_words_ask_for(phrase, op):
    text = f"Hold it as mule activity and keep checking the rest if the amount {phrase}."
    for candidate in ("gt", "gte", "lt", "lte", "eq", "neq"):
        refused = sanity.problem(text, leaf("event.amount", candidate, 500)) is not None
        assert refused is (candidate != op), candidate


def test_a_number_also_said_bare_may_be_compared_exactly():
    text = "Hold it if the amount is equal to 500, or the account balance is 500 or more."
    when = {"any": [leaf("event.amount", "eq", 500), leaf("account.balance", "gte", 500)]}
    assert sanity.problem(text, when) is None


WINDOW = "Hold it if this account has made at least 30 outgoing payments in the 45 minutes before this one."


@pytest.mark.parametrize("fact,ok", [
    ("unknown.out_count_45m", True), ("f.out_count_30m", False), ("f.out_cnt_60m", False),
])
def test_a_window_the_table_lacks_must_stay_unknown(fact, ok):
    assert (sanity.problem(WINDOW, leaf(fact, "gte", 30)) is None) is ok


def test_the_window_must_be_the_features_window_not_another_number_in_the_text():
    text = "Hold it if at least 10 failed logins happened in the 30 minutes before this one."
    assert sanity.problem(text, leaf("f.failed_logins_30m", "gte", 10)) is None
    assert sanity.problem(text, leaf("f.out_count_10m", "gte", 30)) is not None


@pytest.mark.parametrize("text,when", [
    ("Hold it if the SIM was swapped in the 30 minutes before this one.", leaf("f.mins_since_sim_swap", "lte", 30)),
    ("Hold it if the SIM was swapped 60 minutes ago or less.", leaf("f.mins_since_sim_swap", "lte", 60)),
    ("Hold it if the SIM was swapped no more than 10 minutes before this one.",
     leaf("f.mins_since_sim_swap", "lte", 10)),
    ("Hold it if at least 20 minutes have passed since the latest login.", leaf("f.mins_since_login", "gte", 20)),
])
def test_minutes_since_wording_is_not_mistaken_for_a_window(text, when):
    assert sanity.problem(text, when) is None


KNOWN_GOOD = [(t, a) for t, a in DESK + CONFUSABLE + MORE] + [
    (text, {k: v for k, v in answer.items() if k != "n"})
    for text, answer in zip(EXAMPLE_TEXTS, EXAMPLE_ANSWER["rules"])]


@pytest.mark.parametrize("text,expected", KNOWN_GOOD)
def test_no_correct_answer_is_refused(text, expected):
    when = json.loads(json.dumps(expected["when"]).replace("unknown.*", "unknown.x"))
    assert sanity.problem(text, when) is None
