"""Shared test builders. Requests go through the real app in-process."""
import asyncio
import itertools

import httpx

from app.main import app

_ids = itertools.count()

CUSTOMER = {
    "id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
    "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi",
}


def ts(minute: int) -> str:
    return f"2026-12-10T{23 + minute // 60 - (24 if minute >= 60 else 0):02d}:{minute % 60:02d}:00+06:00"


def event(session: str, seq: int, kind: str, **fields) -> dict:
    return {"session_id": session, "seq": seq, "type": kind, "ts": ts(seq), "received_at": ts(seq), **fields}


def start(session=None, capacity=5, gap=200, rules=None, balances=None) -> dict:
    session = session or f"T-{next(_ids)}"
    balances = balances or {"A-1": 1000, "A-2": 0}
    return event(session, 1, "SESSION_START", config={
        "night_start": ts(0), "night_end": ts(59), "hold_capacity_per_hour": capacity,
        "gap_timeout_ms": gap,
        "accounts": [{"account_id": a, "customer_id": "C" + a[1:], "balance": b} for a, b in balances.items()],
        "rules": rules or {"version": "v", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    })


def transfer(session, seq, amount, rail="NPSB", payee="X-9", first_seen=None, **extra) -> dict:
    return event(session, seq, "TRANSFER", customer=CUSTOMER, account_id="A-1", amount=amount, rail=rail,
                 device_id="D-1", geo="Dhaka",
                 counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **extra)


def run(coro_fn):
    async def main():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await coro_fn(client)
    return asyncio.run(main())


async def post(client, payload):
    if isinstance(payload, (bytes, str)):
        response = await client.post("/decide", content=payload)
    else:
        response = await client.post("/decide", json=payload)
    return response.status_code, response.json()
