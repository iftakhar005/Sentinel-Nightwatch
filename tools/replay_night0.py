#!/usr/bin/env python3
"""Replay the practice night against a running service and diff the answers.

    python tools/replay_night0.py                      # http://localhost:8000
    BASE_URL=https://x.onrender.com python tools/replay_night0.py

Waves other than "seq" are sent concurrently, in the order the file's `waves`
entry gives, 50 ms apart. Every body field except `explanation` is compared.
The session_id gets a random suffix so reruns against a live server are fresh.
"""
import asyncio
import json
import os
import sys
import uuid
from itertools import groupby
from pathlib import Path

import httpx

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "docs" / "Night_Watch_Night_0.json"
STAGGER_S = 0.05
IGNORED = {"explanation"}


def canon(value):
    """Type-strict comparison key (so 1, 1.0 and true all differ)."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def diff(expected_status, expected, status, body):
    problems = []
    if status != expected_status:
        problems.append(f"status: expected {expected_status}, got {status}")
    if not isinstance(body, dict):
        return problems + [f"body is not a JSON object: {body!r}"]
    for key in sorted((set(expected) | set(body)) - IGNORED):
        if key not in body:
            problems.append(f"{key}: missing, expected {canon(expected[key])}")
        elif key not in expected:
            problems.append(f"{key}: unexpected field {canon(body[key])}")
        elif canon(expected[key]) != canon(body[key]):
            problems.append(f"{key}: expected {canon(expected[key])}, got {canon(body[key])}")
    if "explanation" in expected and not isinstance(body.get("explanation"), str):
        problems.append("explanation: must be a string")
    return problems


def group_waves(night):
    """Yield lists of deliveries; a list longer than one is sent concurrently."""
    key = lambda d: (d["wave"], d.get("block"))
    for (kind, block), group in groupby(night["deliveries"], key=key):
        items = list(group)
        if kind == "seq":
            for item in items:
                yield [item]
            continue
        order = []
        waves = night.get("waves") or []
        if isinstance(block, int) and block < len(waves):
            order = waves[block].get("order") or []
        ordered = []
        for seq in order:
            for i, item in enumerate(items):
                if item["event"].get("seq") == seq:
                    ordered.append(items.pop(i))
                    break
        yield ordered + items


async def send(client, delivery, session_suffix, delay):
    await asyncio.sleep(delay)
    event = dict(delivery["event"])
    if "session_id" in event:
        event["session_id"] += session_suffix
    try:
        response = await client.post("/decide", json=event)
        try:
            body = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}"


async def replay(client, night, verbose=True):
    suffix = "-" + uuid.uuid4().hex[:8]
    failed = total = 0
    for wave in group_waves(night):
        results = await asyncio.gather(
            *(send(client, d, suffix, i * STAGGER_S) for i, d in enumerate(wave))
        )
        for delivery, (status, body) in zip(wave, results):
            total += 1
            event = delivery["event"]
            problems = diff(delivery["status"], delivery["body"], status, body)
            failed += bool(problems)
            if verbose:
                mark = "FAIL" if problems else "ok  "
                print(f"{mark} seq={event.get('seq')} {event.get('type')}")
                for problem in problems:
                    print(f"       {problem}")
    return total, failed


async def main():
    base_url = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_FILE
    night = json.loads(path.read_text(encoding="utf-8"))
    async with httpx.AsyncClient(base_url=base_url, timeout=8.0) as client:
        health = await client.get("/health", timeout=90.0)
        if health.status_code != 200 or health.json() != {"status": "ok"}:
            sys.exit(f"/health failed: {health.status_code} {health.text}")
        total, failed = await replay(client, night)
    print(f"\n{total - failed}/{total} deliveries match ({base_url})")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
