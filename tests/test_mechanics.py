"""Money, holds, verdicts, freezes and ruleset failures (Problem Statement §10, Rule Language §1.8)."""
import pytest

from tests.bank_night import Night, rule, ruleset, ts
from tests.helpers import post, run

pytestmark = pytest.mark.usefixtures("injected")

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def over(amount):
    return {"fact": "event.amount", "op": "gte", "value": amount}


HOLD_ALL = ruleset(default="HOLD")


def night(scenario, **kwargs):
    async def go(client):
        await scenario(Night(client, **kwargs))

    run(go)


def summary(body):
    return body["decision"], body["reason_codes"], body["balance_after"]


def test_freeze_declines_later_money_out_but_still_credits_money_in():
    async def scenario(n):
        await n.start(ruleset(rule("R", over(500), "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)))
        body = await n.event("TRANSFER", amount=600)
        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert summary(body) == ("DECLINE", ["ACCOUNT_TAKEOVER"], 1000)
        for kind in OUT:
            body = await n.event(kind, amount=1)
            assert summary(body) == ("DECLINE", ["ACCOUNT_FROZEN"], 1000)
            assert (body["matched_rules"], body["actions"]) == ([], [])
        assert summary(await n.event("SALARY_CREDIT", amount=50)) == ("APPROVE", ["NONE"], 1050)
        assert summary(await n.event("REMITTANCE_IN", amount=50)) == ("APPROVE", ["NONE"], 1100)
        assert (await n.event("BILL_PAY", account="A-2", customer="C-2", amount=1))["decision"] == "APPROVE"

    night(scenario, balances={"A-1": 1000, "A-2": 1000})


def test_no_freeze_unless_the_final_decision_is_decline_with_a_freezing_rule():
    async def scenario(n):
        await n.start(ruleset(rule("R", over(500), "DECLINE", "MULE_ACTIVITY")))
        assert (await n.event("TRANSFER", amount=600))["actions"] == []
        assert (await n.event("TRANSFER", amount=1))["decision"] == "APPROVE"

    night(scenario)


@pytest.mark.parametrize("decision", ["APPROVE", "HOLD", "DECLINE"])
def test_fraud_verdict_marks_the_payee_whatever_we_decided(decision):
    seen = {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}

    async def scenario(n):
        await n.start(ruleset(rule("SEEN", seen, "DECLINE", "MULE_ACTIVITY"), default=decision))
        first = await n.event("TRANSFER", payee="X-9")
        assert first["facts"] == {"counterparty.confirmed_fraud": False}
        ref = n.seq_sent
        await n.verdict(ref, "FRAUD")
        later = await n.event("TRANSFER", payee="X-9")
        assert later["facts"] == {"counterparty.confirmed_fraud": True}
        assert later["matched_rules"] == ["SEEN"]
        assert (await n.event("TRANSFER", payee="X-8"))["facts"] == {"counterparty.confirmed_fraud": False}

    night(scenario)


def test_legit_on_a_held_internal_transfer_credits_the_receiver():
    async def scenario(n):
        await n.start(HOLD_ALL)
        assert summary(await n.event("TRANSFER", rail="INTERNAL", payee="A-2", amount=300)) == ("HOLD", ["NONE"], 700)
        ref = n.seq_sent
        assert (await n.event("SALARY_CREDIT", account="A-2", customer="C-2", amount=1))["balance_after"] == 1
        await n.verdict(ref, "LEGIT")
        assert (await n.event("SALARY_CREDIT", account="A-2", customer="C-2", amount=1))["balance_after"] == 302
        assert (await n.event("SALARY_CREDIT", amount=1))["balance_after"] == 701

    night(scenario, balances={"A-1": 1000, "A-2": 0})


def test_verdicts_with_no_money_effect():
    async def balances(n):
        one = await n.event("SALARY_CREDIT", amount=1)
        two = await n.event("SALARY_CREDIT", account="A-2", customer="C-2", amount=1)
        return one["balance_after"] - 1, two["balance_after"] - 1  # each probe adds 1 afterwards

    async def scenario(n):
        await n.start(ruleset(rule("H", over(300), "HOLD", "MULE_ACTIVITY")))
        await n.event("TRANSFER", rail="INTERNAL", payee="A-2", amount=100)  # approved, not a hold
        approved = n.seq_sent
        await n.verdict(approved, "FRAUD")
        await n.verdict(approved, "LEGIT")
        assert await balances(n) == (900, 100)

        await n.event("TRANSFER", rail="INTERNAL", payee="A-2", amount=300)
        held = n.seq_sent
        await n.verdict(held, "FRAUD")  # released
        assert await balances(n) == (901, 101)
        await n.verdict(held, "LEGIT")  # already resolved
        await n.verdict(held, "FRAUD")
        assert await balances(n) == (902, 102)

        future = n.seq + 1
        await n.verdict(future, "FRAUD")
        await n.event("TRANSFER", rail="INTERNAL", payee="A-2", amount=400)  # the event that verdict named
        assert n.seq_sent == future
        assert await balances(n) == (503, 103)  # still held: the early verdict did nothing

    night(scenario, balances={"A-1": 1000, "A-2": 0})


def test_hold_capacity_is_per_dhaka_clock_hour():
    async def scenario(n):
        await n.start(HOLD_ALL)
        late, midnight = "2026-12-10T23:59:59+06:00", "2026-12-11T00:00:00+06:00"
        assert (await n.event("TRANSFER", "2026-12-10T23:00:00+06:00"))["decision"] == "HOLD"
        over_capacity = await n.event("TRANSFER", late)
        assert (over_capacity["decision"], over_capacity["reason_codes"]) == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"])
        assert (await n.event("TRANSFER", midnight))["decision"] == "HOLD"  # a new hour
        assert (await n.event("TRANSFER", midnight))["decision"] == "APPROVE"

    night(scenario, capacity=1)


def test_a_downgraded_hold_uses_no_capacity_and_resolving_gives_none_back():
    async def scenario(n):
        # Only holds that stay holds are counted: with room for two, the third is the first to be downgraded.
        await n.start(HOLD_ALL)
        decisions = []
        for _ in range(4):
            decisions.append((await n.event("TRANSFER", amount=100))["decision"])
        assert decisions == ["HOLD", "HOLD", "APPROVE", "APPROVE"]
        await n.verdict(2, "FRAUD")
        assert (await n.event("TRANSFER", amount=100))["decision"] == "APPROVE"

    night(scenario, capacity=2)


def test_downgraded_hold_keeps_matched_rules_and_debits_and_credits():
    async def scenario(n):
        await n.start(ruleset(rule("H", over(1), "HOLD", "MULE_ACTIVITY")))
        body = await n.event("TRANSFER", rail="INTERNAL", payee="A-2", amount=100)
        assert (body["decision"], body["reason_codes"], body["matched_rules"], body["balance_after"]) == (
            "APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["H"], 900)
        assert (await n.event("SALARY_CREDIT", account="A-2", customer="C-2", amount=1))["balance_after"] == 101

    night(scenario, capacity=0, balances={"A-1": 1000, "A-2": 0})


def test_reason_codes_of_several_matched_rules():
    async def scenario(n):
        await n.start(ruleset(
            rule("A", over(1), "HOLD", "NONE", priority=1),
            rule("B", over(1), "APPROVE", "CARD_TESTING", priority=2),
            rule("C", over(1), "DECLINE", "MULE_ACTIVITY", priority=3),
            rule("D", over(1), "HOLD", "CARD_TESTING", priority=4)))
        body = await n.event("TRANSFER")
        assert (body["decision"], body["reason_codes"], body["matched_rules"]) == (
            "DECLINE", ["CARD_TESTING", "MULE_ACTIVITY"], ["A", "B", "C", "D"])

    night(scenario)


def uncompilable(version="bad", default="APPROVE"):
    broken = {"id": "X", "priority": 1, "enabled": True, "text": "uncompilable"}
    return ruleset(broken, default=default, version=version)


def test_failed_session_start_leaves_the_default_and_repeats_the_422():
    async def scenario(n):
        body = await n.start(uncompilable(default="HOLD"), expect=422)
        assert body == {"error": "COMPILATION_FAILED"}
        assert await post(n.client, n.last_payload) == (422, body)
        status, changed = await post(n.client, {**n.last_payload, "ts": ts(1)})
        assert (status, changed) == (409, {"error": "PAYLOAD_MISMATCH"})
        body = await n.event("TRANSFER")
        assert (body["decision"], body["reason_codes"], body["matched_rules"]) == ("HOLD", ["NONE"], [])

    night(scenario)


def test_failed_rules_update_keeps_the_previous_rules_and_default():
    async def scenario(n):
        await n.start(ruleset(rule("R", over(500), "DECLINE", "MULE_ACTIVITY"), default="HOLD"))
        body = await n.send("RULES_UPDATE", rules=uncompilable(default="APPROVE"), expect=422)
        assert body == {"error": "COMPILATION_FAILED"}
        failed = n.last_payload
        assert (await n.event("TRANSFER", amount=600))["matched_rules"] == ["R"]
        assert (await n.event("TRANSFER", amount=100))["decision"] == "HOLD"  # old default
        assert await post(n.client, failed) == (422, body)  # even after the night moved on
        await n.send("RULES_UPDATE", rules=ruleset(version="v2"))
        assert (await n.event("TRANSFER", amount=600))["matched_rules"] == []

    night(scenario)
