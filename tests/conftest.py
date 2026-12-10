"""Tests never spend model quota: keys are removed and the provider call is blocked.

Only tests marked `live` may reach a real model, and they are skipped unless RUN_LIVE=1.
"""
import json

import pytest

from app import providers, sessions
from app.compiler import CompileError


def pytest_configure(config):
    config.addinivalue_line("markers", "live: calls a real model and spends free-tier quota")


@pytest.fixture(autouse=True)
def no_live_models(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return
    for provider in providers.PROVIDERS.values():
        monkeypatch.delenv(provider.key_env, raising=False)
        monkeypatch.delenv(provider.key_env + "S", raising=False)

    async def blocked(*args, **kwargs):
        raise RuntimeError("a test tried to call a real model; stub providers.call")

    monkeypatch.setattr(providers, "call", blocked)


@pytest.fixture
def injected(monkeypatch):
    """Replace the compiler: each rule's text is its compiled form as JSON, or "uncompilable"."""

    async def compile_ruleset(ruleset):
        enabled = [r for r in ruleset["rules"] if r["enabled"]]
        if any(r["text"] == "uncompilable" for r in enabled):
            raise CompileError("injected failure")
        return {"default": ruleset["default"],
                "rules": [{"id": r["id"], "priority": r["priority"], "enabled": True, **json.loads(r["text"])}
                          for r in enabled]}

    monkeypatch.setattr(sessions, "compile_ruleset", compile_ruleset)
