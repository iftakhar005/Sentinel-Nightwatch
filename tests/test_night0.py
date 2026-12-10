"""The whole practice night, in-process, with the compiler replaced by the hand-compiled rules."""
import json

import app.sessions
from tests.helpers import run
from tests.p03_rules import fake_compile
from tools.replay_night0 import DEFAULT_FILE, replay


def test_night0(monkeypatch):
    monkeypatch.setattr(app.sessions, "compile_ruleset", fake_compile)
    night = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))

    async def go(client):
        total, failed = await replay(client, night)
        assert (total, failed) == (7, 0)

    run(go)
