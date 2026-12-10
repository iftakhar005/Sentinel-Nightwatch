#!/usr/bin/env python3
"""Stress a running service with three nights at once. Uses no model quota.

    python tools/stress_live.py                                   # http://localhost:8000
    BASE_URL=https://x.onrender.com python tools/stress_live.py

The rulesets have no rules, only a default decision, so nothing is ever compiled. Every money
answer is checked against an independent ledger kept here, applied strictly in seq order.
"""
import asyncio
import json
import os
import random
import sys
import time
import uuid

import httpx

LIMIT_S = 8.0
GAP_MS = 1500
BURST = 30
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
            "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def ts(seq: int) -> str:
    return f"2026-12-10T23:{min(seq, 59):02d}:00+06:00"


class Night:
    def __init__(self, client, name, balances, default, capacity, report):
        self.client, self.name, self.report = client, name, report
        self.session = f"stress-{name}-{uuid.uuid4().hex[:8]}"
        self.balances = dict(balances)  # the ledger: what the service must agree with
        self.default, self.capacity = default, capacity
        self.holds: dict[int, dict] = {}
        self.held = 0

    def check(self, what, ok, detail=""):
        self.report.setdefault(what, [0, []])
        self.report[what][0] += 1
        if not ok:
            self.report[what][1].append(f"night {self.name}: {detail}")

    def event(self, seq, kind, **fields):
        return {"session_id": self.session, "seq": seq, "type": kind, "ts": ts(seq), "received_at": ts(seq), **fields}

    def start(self):
        accounts = [{"account_id": a, "customer_id": "C-1", "balance": b} for a, b in self.balances.items()]
        return self.event(1, "SESSION_START", config={
            "night_start": ts(0), "night_end": ts(59), "hold_capacity_per_hour": self.capacity,
            "gap_timeout_ms": GAP_MS, "accounts": accounts,
            "rules": {"version": "stress", "default": {"decision": self.default, "reason": "NONE"}, "rules": []}})

    def money(self, seq, kind, account, amount, to=None):
        base = {"customer": CUSTOMER, "account_id": account, "amount": amount}
        if kind == "TRANSFER":
            return self.event(seq, kind, rail="INTERNAL", device_id="D-1", geo="Dhaka",
                              counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": None}, **base)
        if kind == "MFS_CASHOUT":
            return self.event(seq, kind, agent_id="AG-1", geo="Dhaka", **base)
        if kind == "CARD_TXN":
            return self.event(seq, kind, card_id="CD-1", entry_mode="POS",
                              merchant={"id": "M-1", "category": "grocery", "country": "BD"}, **base)
        return self.event(seq, kind, biller_category="power", **base)

    def apply(self, event):
        """Apply to the ledger; return the fields the service must answer with."""
        kind = event["type"]
        if kind == "ANALYST_VERDICT":
            held = self.holds.pop(event["ref_seq"], None)
            if held and event["verdict"] == "FRAUD":
                self.balances[held["account_id"]] += held["amount"]
            elif held:
                self.credit(held)
            return dict(ACK)
        if "amount" not in event:
            return dict(ACK)
        account, amount = event["account_id"], event["amount"]
        if self.balances[account] < amount:
            decision, reason = "DECLINE", "INSUFFICIENT_FUNDS"
        else:
            decision, reason = self.default, "NONE"
            if decision == "HOLD" and self.held >= self.capacity:
                decision, reason = "APPROVE", "HOLD_CAPACITY_EXCEEDED"
            if decision != "DECLINE":
                self.balances[account] -= amount
            if decision == "APPROVE":
                self.credit(event)
            if decision == "HOLD":
                self.held += 1
                self.holds[event["seq"]] = event
        return {"decision": decision, "reason_codes": [reason], "matched_rules": [], "actions": [],
                "balance_after": self.balances[account]}

    def credit(self, event):
        if event["type"] == "TRANSFER":
            self.balances[event["counterparty"]["account_id"]] += event["amount"]

    async def send(self, payload):
        """(status, body, seconds). Payload is a dict, or bytes sent as they are."""
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        began = time.monotonic()
        try:
            response = await self.client.post("/decide", content=raw,
                                              headers={"content-type": "application/json"})
            status, body = response.status_code, response.json()
        except (httpx.HTTPError, ValueError) as error:
            status, body = None, {"error": type(error).__name__}
        took = time.monotonic() - began
        self.report.setdefault("_times", []).append(took)
        self.check("answered in under 8s", took < LIMIT_S, f"{took:.1f}s for status {status}")
        return status, body, took

    def compare(self, what, event, answer, expected):
        status, body, _ = answer
        got = {k: v for k, v in body.items() if k not in ("explanation", "facts")}
        self.check(what, status == 200 and got == expected,
                   f"seq {event['seq']} expected {expected}, got {status} {body}")
        if "balance_after" in body:
            self.check("balances never negative", body["balance_after"] >= 0, f"seq {event['seq']}: {body}")

    async def play(self, stale_after):
        start = self.start()
        self.compare("session start", start, await self.send(start), ACK)

        # 30 requests at once in a shuffled order, on the same three accounts.
        dice = random.Random(self.name)
        events = []
        for seq in range(2, 2 + BURST):
            if self.default == "HOLD" and seq in (20, 24, 28):
                events.append(self.event(seq, "ANALYST_VERDICT", ref_seq=seq - 17,
                                         verdict="FRAUD" if seq != 24 else "LEGIT"))
                continue
            kind = dice.choice(["TRANSFER", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"])
            account, other = dice.sample(["A-1", "A-2", "A-3"], 2)
            events.append(self.money(seq, kind, account, dice.randrange(50, 900), to=other))
        expected = [self.apply(e) for e in events]
        order = list(range(BURST))
        dice.shuffle(order)
        answers = dict(zip(order, await asyncio.gather(*(self.send(events[i]) for i in order))))
        for i, event in enumerate(events):
            self.compare("burst of 30 matches the ledger", event, answers[i], expected[i])
        declined = sum(e.get("reason_codes") == ["INSUFFICIENT_FUNDS"] for e in expected)
        self.check("burst overdraws the accounts", declined > 0, "nothing was declined for funds")
        seq = 2 + BURST

        # seq k+1 arrives 50 ms before seq k.
        first, second = self.money(seq, "BILL_PAY", "A-1", 10), self.money(seq + 1, "BILL_PAY", "A-1", 15)
        wanted = [self.apply(first), self.apply(second)]
        late = asyncio.create_task(self.send(second))
        await asyncio.sleep(0.05)
        self.compare("out of order", first, await self.send(first), wanted[0])
        self.compare("out of order", second, await late, wanted[1])
        seq += 2

        # seq k is lost: k+1 waits out the gap, and k is stale when it finally comes.
        lost, later = self.money(seq, "BILL_PAY", "A-2", 5), self.money(seq + 1, "BILL_PAY", "A-2", 7)
        wanted = self.apply(later)
        answer = await self.send(later)
        self.compare("dropped seq: later one answered", later, answer, wanted)
        took = answer[2]
        self.check("dropped seq: waited the 1.5s gap", 1.4 <= took < 4, f"answered after {took:.2f}s")
        await asyncio.sleep(stale_after)
        status, body, _ = await self.send(lost)
        self.check("late seq is STALE_SEQ", (status, body) == (409, {"error": "STALE_SEQ"}), f"{status} {body}")
        seq += 2

        # Duplicates: the same payload twice at once, then again, then changed.
        event = self.money(seq, "MFS_CASHOUT", "A-3", 3)
        wanted = self.apply(event)
        one, two = await asyncio.gather(self.send(event), self.send(event))
        self.compare("duplicates", event, one, wanted)
        again = await self.send({**event, "received_at": ts(59)})
        for copy in (two, again):
            self.check("duplicate gets the identical response", copy[:2] == one[:2], f"{copy[:2]} vs {one[:2]}")
        for old in (events[0], event):
            if "amount" in old:
                status, body, _ = await self.send({**old, "amount": old["amount"] + 1})
                self.check("changed duplicate is PAYLOAD_MISMATCH",
                           (status, body) == (409, {"error": "PAYLOAD_MISMATCH"}), f"{status} {body}")
        seq += 1

        # A rejected event does not use up its seq.
        event = self.money(seq, "BILL_PAY", "A-1", 1)
        missing = {k: v for k, v in event.items() if k != "amount"}
        for bad, code in (({**event, "amount": "1"}, "INVALID_FIELD"), (missing, "MISSING_FIELD"),
                          (b"{not json", "MALFORMED_JSON")):
            status, body, _ = await self.send(bad)
            self.check("bad event gets its 400", (status, body) == (400, {"error": code}), f"{status} {body}")
        self.compare("valid seq after a 400", event, await self.send(event), self.apply(event))
        seq += 1

        # One small payment per account shows the final balances.
        for account in ("A-1", "A-2", "A-3"):
            event = self.money(seq, "BILL_PAY", account, 1)
            wanted = self.apply(event)
            self.compare("final balances match the ledger", event, await self.send(event), wanted)
            seq += 1


async def stress(client, stale_after=4.2) -> dict:
    """Run the three nights at once; return {check: [times run, [failures]]}."""
    report: dict = {}
    nights = [  # the same account ids on purpose: nights must not touch each other
        Night(client, "rich", {"A-1": 4000, "A-2": 2500, "A-3": 1500}, "APPROVE", 5, report),
        Night(client, "poor", {"A-1": 900, "A-2": 300, "A-3": 100}, "APPROVE", 5, report),
        Night(client, "holds", {"A-1": 3000, "A-2": 2000, "A-3": 1000}, "HOLD", 8, report),
    ]
    await asyncio.gather(*(night.play(stale_after) for night in nights))
    return report


def failures(report: dict) -> list[str]:
    return [f"{what}: {line}" for what, value in report.items() if what != "_times" for line in value[1]]


async def main():
    base_url = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=100)
    async with httpx.AsyncClient(base_url=base_url, timeout=20.0, limits=limits) as client:
        health = await client.get("/health", timeout=90.0)
        if health.status_code != 200:
            sys.exit(f"/health failed: {health.status_code}")
        # Open the connections first, so TLS handshakes do not delay one seq past the gap.
        await asyncio.gather(*(client.get("/health") for _ in range(90)))
        report = await stress(client)
    for what, value in report.items():
        if what != "_times":
            print(f"{'FAIL' if value[1] else 'ok  '} {what}: {value[0] - len(value[1])}/{value[0]}")
            for line in value[1][:5]:
                print(f"       {line}")
    times = sorted(report["_times"])
    print(f"\n{len(times)} requests to {base_url}: median {times[len(times) // 2]:.2f}s, "
          f"95th {times[int(len(times) * .95)]:.2f}s, slowest {times[-1]:.2f}s")
    sys.exit(1 if failures(report) else 0)


if __name__ == "__main__":
    asyncio.run(main())
