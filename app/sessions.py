"""Per-night ordering: buffer, process strictly by seq, give up on lost events, replay duplicates."""
import asyncio
import logging
from dataclasses import dataclass

from .bank import MONEY_EVENTS, Bank
from .compiler import compile_ruleset
from .validation import ApiError

log = logging.getLogger("nightwatch")


@dataclass
class Pending:
    event: dict
    fingerprint: str
    arrived: float
    future: asyncio.Future
    rules_task: asyncio.Task | None


class Session:
    def __init__(self, config: dict):
        self.bank = Bank(config)
        self.gap = config["gap_timeout_ms"] / 1000
        self.lock = asyncio.Lock()
        self.next_seq = 1
        self.buffer: dict[int, Pending] = {}
        self.done: dict[int, tuple[str, tuple[int, dict]]] = {}  # seq -> (fingerprint, response)

    async def submit(self, event: dict, fingerprint: str) -> tuple[int, dict]:
        seq = event["seq"]
        if seq in self.done:
            stored_fingerprint, response = self.done[seq]
            if stored_fingerprint != fingerprint:
                raise ApiError(409, "PAYLOAD_MISMATCH")
            return response

        pending = self.buffer.get(seq)
        if pending is not None:
            if pending.fingerprint != fingerprint:
                raise ApiError(409, "PAYLOAD_MISMATCH")
        else:
            if seq < self.next_seq:
                raise ApiError(409, "STALE_SEQ")
            loop = asyncio.get_running_loop()
            # Compile as soon as the ruleset arrives, not when its turn comes.
            ruleset = None
            if event["type"] == "SESSION_START":
                ruleset = event["config"]["rules"]
            elif event["type"] == "RULES_UPDATE":
                ruleset = event["rules"]
            task = loop.create_task(compile_ruleset(ruleset)) if ruleset else None
            pending = Pending(event, fingerprint, loop.time(), loop.create_future(), task)
            self.buffer[seq] = pending
        return await self._wait(pending)

    async def _wait(self, pending: Pending) -> tuple[int, dict]:
        loop = asyncio.get_running_loop()
        await self._advance()
        while not pending.future.done():
            deadline = min(p.arrived for p in self.buffer.values()) + self.gap
            await asyncio.wait({pending.future}, timeout=max(deadline - loop.time(), 0.01))
            await self._advance()
        return pending.future.result()

    async def _advance(self) -> None:
        """Process every event whose turn has come; skip a gap once a later event waited long enough."""
        loop = asyncio.get_running_loop()
        async with self.lock:
            while self.buffer:
                seq = self.next_seq
                pending = self.buffer.get(seq)
                if pending is None:
                    if loop.time() < min(p.arrived for p in self.buffer.values()) + self.gap:
                        return
                    self.next_seq = min(self.buffer)
                    continue
                try:
                    response = await self.bank.process(pending.event, pending.rules_task)
                except Exception:  # never let one bad event wedge the whole night
                    log.exception("failed to process seq %s", seq)
                    response = (500, {"error": "INTERNAL_ERROR"})
                self.done[seq] = (pending.fingerprint, response)
                del self.buffer[seq]
                self.next_seq = seq + 1
                pending.future.set_result(response)


class Registry:
    def __init__(self):
        self.sessions: dict[str, Session] = {}

    async def decide(self, event: dict, fingerprint: str) -> tuple[int, dict]:
        session = self.sessions.get(event["session_id"])
        if session is None:
            if event["type"] != "SESSION_START":
                raise ApiError(400, "UNKNOWN_SESSION")
            session = self.sessions[event["session_id"]] = Session(event["config"])

        if event["type"] in MONEY_EVENTS:
            accounts = session.bank.balances
            internal = event["type"] == "TRANSFER" and event["rail"] == "INTERNAL"
            if event["account_id"] not in accounts or (
                internal and event["counterparty"]["account_id"] not in accounts
            ):
                raise ApiError(400, "UNKNOWN_ACCOUNT")
        return await session.submit(event, fingerprint)
