import asyncio

import pytest

from tests.helpers import event, post, run, start, transfer

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def test_health():
    async def go(client):
        response = await client.get("/health")
        assert (response.status_code, response.json()) == (200, {"status": "ok"})
    run(go)


def mutated(change):
    payload = transfer("nope", 2, 100)
    change(payload)
    return payload


@pytest.mark.parametrize("payload,code", [
    (b"{bad", "MALFORMED_JSON"),
    (b"[1]", "MALFORMED_JSON"),
    (b'{"type": NaN}', "MALFORMED_JSON"),
    (mutated(lambda p: p.pop("amount")), "MISSING_FIELD"),
    (mutated(lambda p: p.update(amount=None)), "MISSING_FIELD"),
    (mutated(lambda p: p["counterparty"].pop("first_seen")), "MISSING_FIELD"),
    (mutated(lambda p: p.pop("type")), "MISSING_FIELD"),
    (mutated(lambda p: p.update(amount=True)), "INVALID_FIELD"),
    (mutated(lambda p: p.update(amount=100.0)), "INVALID_FIELD"),
    (mutated(lambda p: p.update(amount="100")), "INVALID_FIELD"),
    (mutated(lambda p: p.update(amount=0)), "INVALID_FIELD"),
    (mutated(lambda p: p.update(amount=-5)), "INVALID_FIELD"),
    (mutated(lambda p: p.update(rail="SWIFT")), "INVALID_FIELD"),
    (mutated(lambda p: p.update(ts="2026-12-10T23:00:00Z")), "INVALID_FIELD"),
    (mutated(lambda p: p.update(ts="2026-02-30T23:00:00+06:00")), "INVALID_FIELD"),
    (mutated(lambda p: p.update(session_id="")), "INVALID_FIELD"),
    (mutated(lambda p: p.update(type="NOPE")), "UNKNOWN_TYPE"),
    (mutated(lambda p: None), "UNKNOWN_SESSION"),
])
def test_validation(payload, code):
    async def go(client):
        assert await post(client, payload) == (400, {"error": code})
    run(go)


def test_unknown_account_and_invalid_event_keeps_its_turn():
    async def go(client):
        begin = start()
        s = begin["session_id"]
        assert await post(client, begin) == (200, ACK)
        assert await post(client, transfer(s, 2, 10, rail="INTERNAL", payee="A-77")) == (
            400, {"error": "UNKNOWN_ACCOUNT"})
        status, body = await post(client, transfer(s, 2, 10, memo=None, surprise=1))
        assert status == 200 and body["balance_after"] == 990
    run(go)


def test_out_of_order_duplicates_and_stale():
    async def go(client):
        begin = start()
        s = begin["session_id"]
        await post(client, begin)
        second, third = transfer(s, 2, 600), transfer(s, 3, 600)
        late = asyncio.create_task(post(client, third))
        await asyncio.sleep(0.05)
        _, first_body = await post(client, second)
        _, later_body = await late
        assert first_body["decision"] == "APPROVE"
        assert later_body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert await post(client, dict(second, received_at="2026-12-10T23:59:59+06:00")) == (200, first_body)
        assert await post(client, dict(second, amount=1)) == (409, {"error": "PAYLOAD_MISMATCH"})
        # seq 4 is lost: 5 waits out the gap, then 4 is stale.
        status, _ = await post(client, transfer(s, 5, 1))
        assert status == 200
        assert await post(client, transfer(s, 4, 1)) == (409, {"error": "STALE_SEQ"})
    run(go)


def test_concurrent_rush_never_overspends():
    async def go(client):
        begin = start()
        s = begin["session_id"]
        await post(client, begin)
        results = await asyncio.gather(*(post(client, transfer(s, n, 100)) for n in range(31, 1, -1)))
        approved = [body for _, body in results if body["decision"] == "APPROVE"]
        assert len(approved) == 10
        assert min(body["balance_after"] for body in approved) == 0
    run(go)


def test_holds_capacity_verdicts_and_internal_credit():
    hold_all = {"version": "v", "default": {"decision": "HOLD", "reason": "NONE"}, "rules": []}

    async def go(client):
        begin = start(capacity=2, rules=hold_all)
        s = begin["session_id"]
        await post(client, begin)
        _, a = await post(client, transfer(s, 2, 100, rail="INTERNAL", payee="A-2"))
        _, b = await post(client, transfer(s, 3, 100))
        _, c = await post(client, transfer(s, 4, 100))
        assert (a["decision"], a["balance_after"], b["balance_after"]) == ("HOLD", 900, 800)
        assert (c["decision"], c["reason_codes"], c["balance_after"]) == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], 700)
        await post(client, event(s, 5, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
        await post(client, event(s, 6, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD"))
        await post(client, event(s, 7, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD"))
        _, d = await post(client, transfer(s, 8, 800))
        assert d["balance_after"] == 0  # 700 + 100 released once
    run(go)


def test_health_accepts_head():
    async def go(client):
        assert (await client.head("/health")).status_code == 200
        assert (await client.post("/health")).status_code == 405

    run(go)
