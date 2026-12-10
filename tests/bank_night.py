"""A night driven one event at a time, with rules injected already compiled."""
import itertools
import json
from datetime import datetime, timedelta

from tests.helpers import post

NOW = datetime.fromisoformat("2026-12-11T01:00:00+06:00")
_ids = itertools.count()


def ts(before: int = 0, base: datetime = NOW) -> str:
    return (base - timedelta(seconds=before)).isoformat()


def rule(rule_id, when, decision="APPROVE", reason="NONE", freeze=False, stop=False, priority=10):
    compiled = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
    return {"id": rule_id, "priority": priority, "enabled": True, "text": json.dumps(compiled)}


def ruleset(*rules, default="APPROVE", reason="NONE", version="v"):
    return {"version": version, "default": {"decision": default, "reason": reason}, "rules": list(rules)}


class Night:
    def __init__(self, client, balances=None, capacity=5):
        self.client, self.capacity = client, capacity
        self.balances = balances or {"A-1": 10**12, "A-2": 10**12}
        self.session = f"N-{next(_ids)}"
        self.seq = 1

    async def start(self, rules=None, expect=200):
        accounts = [{"account_id": a, "customer_id": "C" + a[1:], "balance": b} for a, b in self.balances.items()]
        return await self.send("SESSION_START", ts(3 * 3600), expect=expect, config={
            "night_start": ts(3 * 3600), "night_end": ts(-3 * 3600), "hold_capacity_per_hour": self.capacity,
            "gap_timeout_ms": 100, "accounts": accounts, "rules": rules or ruleset()})

    async def send(self, kind, at=None, expect=200, **fields):
        self.seq_sent = self.seq
        payload = {"session_id": self.session, "seq": self.seq, "type": kind, "ts": at or ts(),
                   "received_at": at or ts(), **fields}
        status, body = await post(self.client, payload)
        assert status == expect, (kind, status, body)
        self.seq += 1
        self.last_payload = payload
        return body

    async def event(self, kind, at=None, *, amount=700, account="A-1", customer="C-1", avg=30000, home="Rajshahi",
                    card="CD-1", device="D-1", payee="X-9", first_seen=None, memo=None, agent="AG-1",
                    success=False, method="SMS_OTP", new_device="D-NEW", geo="Dhaka", rail="NPSB",
                    expect=200):
        """Any event type, with only the fields that type carries."""
        who = {"id": customer, "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
               "last_active_days": 1, "avg_monthly_out": avg, "home_geo": home}
        money = {"customer": who, "account_id": account, "amount": amount}
        optional = {} if memo is None else {"memo": memo}
        fields = {
            "TRANSFER": lambda: {**money, "rail": rail, "device_id": device, "geo": geo, **optional,
                                 "counterparty": {"account_id": payee, "bank": "B", "name": "N",
                                                  "first_seen": first_seen}},
            "MFS_CASHOUT": lambda: {**money, "agent_id": agent, "geo": geo, **optional},
            "CARD_TXN": lambda: {**money, "card_id": card, "entry_mode": "POS",
                                 "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"}},
            "BILL_PAY": lambda: {**money, "biller_category": "ELECTRICITY"},
            "SALARY_CREDIT": lambda: {**money, "source": "Acme"},
            "REMITTANCE_IN": lambda: {**money, "source_country": "AE"},
            "LOGIN": lambda: {"customer": who, "device_id": device, "geo": geo, "success": success},
            "PASSWORD_RESET": lambda: {"customer": who, "device_id": device, "method": method},
            "DEVICE_CHANGE": lambda: {"customer": who, "old_device_id": "D-OLD", "new_device_id": new_device},
            "SIM_SWAP": lambda: {"customer": who},
            "BENEFICIARY_ADD": lambda: {"customer": who,
                                        "beneficiary": {"account_id": payee, "bank": "B", "name": "N"}},
        }[kind]()
        return await self.send(kind, at, expect=expect, **fields)

    async def verdict(self, ref_seq, verdict):
        return await self.send("ANALYST_VERDICT", ref_seq=ref_seq, verdict=verdict)
