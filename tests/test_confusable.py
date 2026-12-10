"""The confusable keywords of SPEC_NOTES §I.

Offline: each hand-written answer passes validation, and each pair really gives different values.
Live (RUN_LIVE=1, needs a key): every model left in the pool compiles all ten correctly.
"""
import asyncio
import os

import pytest

from app import compiler, providers
from app.bank import Bank
from app.features import fact
from tests.helpers import CUSTOMER, event, transfer
from tests.rule_cases import CONFUSABLE, MORE, same


@pytest.mark.parametrize("text,expected", CONFUSABLE + MORE)
def test_expected_answer_passes_schema_and_sanity(text, expected):
    got = compiler.check_rule(expected, text)
    assert same(got, expected)


def test_each_pair_differs_on_the_same_night():
    def cashout(minute, memo):
        return event("s", minute, "MFS_CASHOUT", customer=CUSTOMER, account_id="A-1", amount=200,
                     agent_id="G", geo="Dhaka", memo=memo)

    def failed_login(minute, customer, device):
        return event("s", minute, "LOGIN", customer={**CUSTOMER, "id": customer}, device_id=device,
                     geo="Dhaka", success=False)

    bank = Bank({"accounts": [], "hold_capacity_per_hour": 1,
                 "rules": {"default": {"decision": "APPROVE", "reason": "NONE"}}})
    bank.history = [
        failed_login(12, "C-1", "D-9"),  # 28 minutes ago: inside 30, outside 25
        {**transfer("s", 20, 50, payee="X-9"), "account_id": "A-2"},
        transfer("s", 25, 100, payee="X-8", memo="send otp"),
        cashout(28, "rent"),
        failed_login(30, "C-2", "D-1"),  # same device, another customer
    ]
    now = transfer("s", 40, 15000, payee="X-9")
    value = {name: fact(name, now, bank) for name in (
        "f.payers_60m", "f.senders_to_cp_60m", "f.out_sum_30m", "f.out_sum_30m_inc", "f.failed_25m",
        "f.failed_logins_30m", "f.dev_fail_30m", "f.cash_count_60m", "f.cashouts_10m", "f.last_memo",
        "f.last_out_memo")}
    assert value == {
        "f.payers_60m": 1, "f.senders_to_cp_60m": 2,
        "f.out_sum_30m": 300, "f.out_sum_30m_inc": 15300,
        "f.failed_25m": 0, "f.failed_logins_30m": 1, "f.dev_fail_30m": 1,
        "f.cash_count_60m": 1, "f.cashouts_10m": 0,
        "f.last_memo": "send otp", "f.last_out_memo": "rent",
    }


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("RUN_LIVE"), reason="set RUN_LIVE=1 to spend real quota")
@pytest.mark.parametrize("entry", [e for e in providers.pool() if e.key == 0] or [None], ids=lambda e: e.name if e else "no-key")
def test_live_model(entry):
    if entry is None:
        pytest.skip("no provider key in the environment")
    texts = [text for text, _ in CONFUSABLE]
    output = asyncio.run(providers.call(entry, texts, timeout=20.0))
    got = compiler.parse_output(output, texts)
    wrong = [n for n, ((_, expected), rule) in enumerate(zip(CONFUSABLE, got), 1)
             if rule is None or not same(rule, expected)]
    assert not wrong
