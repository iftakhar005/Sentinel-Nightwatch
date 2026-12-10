"""The whole practice night through the real compiler, with only the model's reply mocked."""
import json

from app import compiler, providers
from tests.helpers import run
from tests.mock_models import mock_call
from tools.replay_night0 import DEFAULT_FILE, replay


def test_night0(monkeypatch):
    compiler._cache.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    monkeypatch.setattr(providers, "call", mock_call)
    night = json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))

    async def go(client):
        total, failed = await replay(client, night)
        assert (total, failed) == (7, 0)

    run(go)


def test_tests_cannot_reach_a_real_model():
    assert providers.pool() == []
