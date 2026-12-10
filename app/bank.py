"""The bank's state for one night and the decision pipeline (Problem Statement §10)."""
import asyncio
from collections import Counter

from .compiler import CompileError
from .rules import evaluate

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_EVENTS = MONEY_IN | MONEY_OUT


def ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


class Bank:
    def __init__(self, config: dict):
        self.balances = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.hold_capacity = config["hold_capacity_per_hour"]
        default = config["rules"]["default"]
        self.ruleset = {"default": default, "rules": []}
        self.history: list[dict] = []  # processed events, in seq order
        self.by_seq: dict[int, dict] = {}
        self.open_holds: dict[int, dict] = {}  # seq of the held event -> the event
        self.hold_counts: Counter = Counter()  # Dhaka clock hour -> final holds
        self.frozen: set[str] = set()
        self.fraud_payees: set[str] = set()

    async def process(self, event: dict, rules_task: asyncio.Task | None) -> tuple[int, dict]:
        status, body = 200, None
        kind = event["type"]
        if rules_task is not None:
            try:
                self.ruleset = await asyncio.shield(rules_task)
            except CompileError:
                # §1.8: a failed SESSION_START leaves only the default, a failed update changes nothing.
                status, body = 422, {"error": "COMPILATION_FAILED"}
        elif kind in MONEY_EVENTS:
            body = self._money(event)
        elif kind == "ANALYST_VERDICT":
            self._verdict(event)
        self.history.append(event)
        self.by_seq[event["seq"]] = event
        return status, body or ack()

    def _credit_internal(self, event: dict) -> None:
        if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
            self.balances[event["counterparty"]["account_id"]] += event["amount"]

    def _money(self, event: dict) -> dict:
        account, amount = event["account_id"], event["amount"]
        matched: list[str] = []
        actions: list[dict] = []
        facts = None

        if event["type"] in MONEY_IN:
            self.balances[account] += amount
            decision, reasons = "APPROVE", ["NONE"]
            why = "money coming in is always credited"
        elif account in self.frozen:
            decision, reasons = "DECLINE", ["ACCOUNT_FROZEN"]
            why = "the account is frozen"
        elif self.balances[account] < amount:
            decision, reasons = "DECLINE", ["INSUFFICIENT_FUNDS"]
            why = f"available balance {self.balances[account]} is lower than {amount}"
        else:
            outcome = evaluate(self.ruleset, event, self)
            decision, reasons = outcome.decision, outcome.reasons
            matched, facts = outcome.matched, outcome.facts
            why = "matched " + (", ".join(matched) or "no rule, default applied")

            hour = event["ts"][:13]
            if decision == "HOLD":
                if self.hold_counts[hour] >= self.hold_capacity:
                    decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                    why += "; analyst capacity for this hour is used up"
                else:
                    self.hold_counts[hour] += 1
            if decision == "DECLINE" and outcome.freeze:
                self.frozen.add(account)
                actions = [{"type": "FREEZE", "account_id": account}]

            if decision == "APPROVE":
                self.balances[account] -= amount
                self._credit_internal(event)
            elif decision == "HOLD":
                self.balances[account] -= amount
                self.open_holds[event["seq"]] = event

        body = {
            "decision": decision,
            "reason_codes": reasons,
            "matched_rules": matched,
            "actions": actions,
            "balance_after": self.balances[account],
            "explanation": f"{decision}: {why}.",
        }
        if facts is not None:
            body["facts"] = facts
            if facts:
                body["explanation"] += " Facts: " + ", ".join(f"{k}={v}" for k, v in facts.items())
        return body

    def _verdict(self, event: dict) -> None:
        ref, fraud = event["ref_seq"], event["verdict"] == "FRAUD"
        held = self.open_holds.pop(ref, None)
        if held is not None:
            if fraud:
                self.balances[held["account_id"]] += held["amount"]  # released
            else:
                self._credit_internal(held)  # captured: the debit already happened
        past = self.by_seq.get(ref)
        if fraud and past is not None and past["type"] == "TRANSFER":
            self.fraud_payees.add(past["counterparty"]["account_id"])
