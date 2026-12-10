"""Compiler behaviour with the LLM stubbed out: no key or network needed."""
import asyncio
import json

import httpx
import pytest

import app.compiler as compiler
from app.prompt import EXAMPLE_ANSWER, EXAMPLE_TEXTS
from tests.helpers import post, run, start, transfer

RULESET = {"version": "v", "default": {"decision": "HOLD", "reason": "NONE"}, "rules": [
    {"id": "b", "priority": 2, "enabled": True, "text": EXAMPLE_TEXTS[1]},
    {"id": "off", "priority": 1, "enabled": False, "text": "never sent"},
]}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    compiler._cache.clear()
    compiler._resting.clear()
    monkeypatch.setenv("GEMINI_MODEL", "model-a,model-b")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def answers(monkeypatch, *outputs):
    calls = []

    async def fake(model, texts):
        calls.append(texts)
        return outputs[min(len(calls), len(outputs)) - 1]

    monkeypatch.setattr(compiler, "_gemini", fake)
    return calls


GOOD = json.dumps({"rules": [dict(EXAMPLE_ANSWER["rules"][1], n=0)]})


def test_retry_then_cache_and_disabled_rules_skipped(monkeypatch):
    calls = answers(monkeypatch, "not json", GOOD)
    compiled = asyncio.run(compiler.compile_ruleset(RULESET))
    assert [r["id"] for r in compiled["rules"]] == ["b"]
    assert calls == [[EXAMPLE_TEXTS[1]]] * 2
    asyncio.run(compiler.compile_ruleset(RULESET))
    assert len(calls) == 2


def test_freeze_comes_from_the_words_not_the_model(monkeypatch):
    silent = "Decline it as mule activity and keep checking the rest, if the memo is \"freeze\"."
    spoken = "Decline it as mule activity, freeze the account, and keep checking the rest."
    rule = {"when": {"all": []}, "stop": False,
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True}}
    answers(monkeypatch, json.dumps({"rules": [dict(rule, n=0), dict(rule, n=1, then=dict(rule["then"], freeze=False))]}))
    rules = [{"id": i, "priority": 1, "enabled": True, "text": t} for i, t in (("a", silent), ("b", spoken))]
    compiled = asyncio.run(compiler.compile_ruleset({**RULESET, "rules": rules}))
    assert [r["then"]["freeze"] for r in compiled["rules"]] == [False, True]


def test_group_written_as_a_leaf_is_repaired():
    slip = {"fact": "not", "value": {"fact": "event.amount", "op": "gt", "value": 1}}
    rule = dict(EXAMPLE_ANSWER["rules"][1], n=0, when=slip)
    assert compiler.parse_output(json.dumps({"rules": [rule]}), 1)[0]["when"] == {
        "not": {"fact": "event.amount", "op": "gt", "value": 1}}


@pytest.mark.parametrize("change", [
    {"then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": True}},
    {"then": {"decision": "BLOCK", "reason": "NONE"}},
    {"when": {"fact": "event.amount", "op": "over", "value": 1}},
    {"stop": "yes"},
])
def test_invalid_output_is_rejected(change):
    bad = dict(EXAMPLE_ANSWER["rules"][1], n=0, **change)
    with pytest.raises(ValueError):
        compiler.parse_output(json.dumps({"rules": [bad]}), 1)


def test_busy_model_falls_through_and_then_waits_its_turn(monkeypatch):
    seen = []

    async def fake(model, texts):
        seen.append(model)
        if model == "model-a":
            request = httpx.Request("POST", "https://example.test")
            raise httpx.HTTPStatusError("busy", request=request, response=httpx.Response(503, request=request))
        return GOOD

    monkeypatch.setattr(compiler, "_gemini", fake)
    asyncio.run(compiler.compile_ruleset(RULESET))
    compiler._cache.clear()
    asyncio.run(compiler.compile_ruleset(RULESET))
    assert seen == ["model-a", "model-b", "model-b"]


def test_failed_session_start_is_422_and_default_applies(monkeypatch):
    monkeypatch.setattr(compiler, "BUDGET_S", 0.3)
    answers(monkeypatch, "nope")

    async def go(client):
        begin = start(rules=RULESET)
        s = begin["session_id"]
        failed = (422, {"error": "COMPILATION_FAILED"})
        assert await post(client, begin) == failed
        assert await post(client, begin) == failed
        _, body = await post(client, transfer(s, 2, 10))
        assert (body["decision"], body["matched_rules"], body["facts"]) == ("HOLD", [], {})

    run(go)
