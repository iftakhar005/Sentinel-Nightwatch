"""Compiler behaviour with the providers stubbed out: no key or network needed."""
import asyncio
import json

import httpx
import pytest

import app.compiler as compiler
from app import providers
from app.prompt import EXAMPLE_ANSWER, EXAMPLE_TEXTS
from tests.helpers import post, run, start, transfer

SIM, LOGINS = EXAMPLE_TEXTS
REAL_CALL = providers.call  # taken before the fixtures block it
RULESET = {"version": "v", "default": {"decision": "HOLD", "reason": "NONE"}, "rules": [
    {"id": "b", "priority": 2, "enabled": True, "text": LOGINS},
    {"id": "off", "priority": 1, "enabled": False, "text": "never sent"},
]}
BOTH = {**RULESET, "rules": [{"id": "a", "priority": 1, "enabled": True, "text": SIM},
                             {"id": "b", "priority": 2, "enabled": True, "text": LOGINS}]}
BY_TEXT = dict(zip(EXAMPLE_TEXTS, EXAMPLE_ANSWER["rules"]))


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    compiler._cache.clear()
    compiler._resting.clear()
    monkeypatch.setattr(compiler, "_turn", iter(range(0, 1000, 2)))  # always start at the first model
    monkeypatch.setattr(providers, "VERDICTS", providers.VERDICTS.with_name("no-such-file"))
    for provider in providers.PROVIDERS.values():
        monkeypatch.delenv(provider.key_env, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODELS", "a,b")


def answer(texts, only=None):
    """A correct reply, optionally leaving some rules out."""
    return json.dumps({"rules": [dict(BY_TEXT[t], n=n) for n, t in enumerate(texts) if only is None or t in only]})


def busy(status):
    request = httpx.Request("POST", "https://example.test")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(status, request=request))


def stub(monkeypatch, behaviour):
    """behaviour(model, texts) -> reply string, or an exception to raise."""
    seen = []

    async def fake(entry, texts, timeout=6.0):
        seen.append((entry.model, list(texts)))
        reply = behaviour(entry.model, texts)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(providers, "call", fake)
    return seen


def test_one_call_for_the_whole_ruleset_then_cached(monkeypatch):
    seen = stub(monkeypatch, lambda model, texts: answer(texts))
    asyncio.run(compiler.compile_ruleset(BOTH))
    asyncio.run(compiler.compile_ruleset(BOTH))
    assert seen == [("a", [SIM, LOGINS])]


def test_only_the_failed_rules_go_to_the_next_model(monkeypatch):
    seen = stub(monkeypatch, lambda model, texts: answer(texts, only=[SIM] if model == "a" else None))
    compiled = asyncio.run(compiler.compile_ruleset(BOTH))
    assert seen == [("a", [SIM, LOGINS]), ("b", [LOGINS])]
    assert [r["then"]["decision"] for r in compiled["rules"]] == ["DECLINE", "HOLD"]


def test_a_rule_nobody_can_compile_never_matches_and_is_not_cached(monkeypatch):
    stub(monkeypatch, lambda model, texts: answer(texts, only=[SIM]))
    compiled = asyncio.run(compiler.compile_ruleset(BOTH))
    assert compiled["rules"][1]["when"] == {"any": []}
    assert LOGINS not in compiler._cache


def test_429_moves_on_at_once_and_the_model_cools_down(monkeypatch):
    seen = stub(monkeypatch, lambda model, texts: busy(429) if model == "a" else answer(texts))
    asyncio.run(compiler.compile_ruleset(RULESET))
    compiler._cache.clear()
    asyncio.run(compiler.compile_ruleset(RULESET))
    assert [m for m, _ in seen] == ["a", "b", "b"]


def test_providers_take_turns(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("GROQ_MODELS", "g")
    monkeypatch.setattr(compiler, "_turn", iter(range(10)))
    assert [e.name for e in providers.pool()] == ["gemini:a", "groq:g", "gemini:b"]
    assert [compiler.candidates()[0].name for _ in range(3)] == ["gemini:a", "groq:g", "gemini:b"]


def test_failed_models_leave_the_pool(monkeypatch, tmp_path):
    verdicts = tmp_path / "v.json"
    verdicts.write_text('{"gemini:a": "fail", "gemini:b": "pass"}')
    monkeypatch.setattr(providers, "VERDICTS", verdicts)
    assert [e.model for e in providers.pool()] == ["b"]


def test_keys_come_from_the_list_and_the_single_variable(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEYS", " k1, k2 ,,k1")
    monkeypatch.setenv("GEMINI_API_KEY", "k3")
    assert providers.keys("gemini") == ["k1", "k2", "k3"]
    monkeypatch.delenv("GEMINI_API_KEY")
    assert [(e.model, e.key) for e in providers.pool()] == [("a", 0), ("b", 0), ("a", 1), ("b", 1)]


def test_each_entry_sends_its_own_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2")
    monkeypatch.delenv("GEMINI_API_KEY")
    sent = []

    def reply(request):
        sent.append(request.headers["authorization"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    for entry in providers.pool():
        asyncio.run(REAL_CALL(entry, ["x"]))
    assert sent == ["Bearer k1", "Bearer k1", "Bearer k2", "Bearer k2"]


@pytest.mark.parametrize("status,next_call_goes_to", [
    (429, ("b", 0)),  # only that model on that key rests
    (503, ("b", 0)),  # the model is busy on every key
    (401, ("a", 1)),  # a bad key rests for every model
])
def test_an_error_rests_the_right_thing(monkeypatch, status, next_call_goes_to):
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    compiler._resting.clear()
    first = providers.Entry("gemini", "a", 0)
    monkeypatch.setattr(compiler, "_turn", iter([0, 0]))

    async def fail(entry, texts, timeout=6.0):
        raise busy(status)

    monkeypatch.setattr(providers, "call", fail)
    asyncio.run(compiler._attempt(first, [LOGINS]))
    order = [(e.model, e.key) for e in compiler.candidates()]
    ready = {429: [("b", 0), ("a", 1), ("b", 1), ("a", 0)],
             503: [("b", 0), ("b", 1), ("a", 0), ("a", 1)],
             401: [("a", 1), ("b", 1), ("a", 0), ("b", 0)]}
    assert order == ready[status] and order[0] == next_call_goes_to


def test_more_keys_do_not_mean_more_answers_for_a_stubborn_rule(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2,k3,k4,k5")
    seen = stub(monkeypatch, lambda model, texts: answer(texts, only=[SIM]))
    asyncio.run(compiler.compile_ruleset(BOTH))
    assert len(seen) == compiler.MAX_ANSWERS


def use_puq(monkeypatch, handler):
    """Real providers.call against a fake puq.ai."""
    monkeypatch.setenv("PUQ_API_KEY", "pk")
    monkeypatch.setenv("PUQ_MODELS", "gemini-x")
    client = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient",
                        lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    return providers.Entry("puq", "gemini-x")


def test_puq_falls_back_to_token_auth_and_sets_max_tokens(monkeypatch):
    sent = []

    def handler(request):
        sent.append((request.headers["authorization"], json.loads(request.content)["max_tokens"]))
        if request.headers["authorization"].startswith("Bearer"):
            return httpx.Response(401)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    entry = use_puq(monkeypatch, handler)
    assert asyncio.run(REAL_CALL(entry, ["x"])) == "{}"
    assert sent == [("Bearer pk", 4096), ("Token pk", 4096)]


def test_a_first_model_leads_every_call_and_402_skips_it_for_a_minute(monkeypatch, tmp_path):
    verdicts = tmp_path / "v.json"
    verdicts.write_text('{"puq:gemini-x": "first"}')
    monkeypatch.setattr(providers, "VERDICTS", verdicts)
    monkeypatch.setattr(compiler, "_turn", iter(range(10)))
    monkeypatch.setenv("PUQ_API_KEY", "pk")
    monkeypatch.setenv("PUQ_MODELS", "gemini-x")
    assert [compiler.candidates()[0].name for _ in range(3)] == ["puq:gemini-x"] * 3
    seen = stub(monkeypatch, lambda model, texts: busy(402) if model == "gemini-x" else answer(texts))
    asyncio.run(compiler.compile_ruleset(RULESET))
    assert [model for model, _ in seen][0] == "gemini-x" and len(seen) == 2
    assert compiler.candidates()[-1].name == "puq:gemini-x"
    assert 0 < compiler._resting["puq key 1"] - compiler.time.monotonic() <= 60


@pytest.mark.parametrize("change", [
    {"then": {"decision": "BLOCK", "reason": "NONE"}},
    {"when": {"fact": "event.amount", "op": "over", "value": 1}},
    {"when": {"fact": "f.failed_logins_30m", "op": "gte", "value": 2}},  # the text says 45
    {"when": {"fact": "f.failed_logins_45m", "op": "gte", "value": 3}},  # the text says 2
    {"when": {"fact": "event.memo", "op": "eq", "value": "invented"}},
])
def test_invalid_rule_is_rejected(change):
    bad = dict(EXAMPLE_ANSWER["rules"][1], n=0, **change)
    assert compiler.parse_output(json.dumps({"rules": [bad]}), [LOGINS]) == [None]


def test_freeze_and_stop_come_from_the_words_not_the_model():
    text = 'Decline it as mule activity and keep checking the rest, if the memo is "freeze".'
    rule = {"n": 0, "when": {"fact": "event.memo", "op": "eq", "value": "freeze"}, "stop": True,
            "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True}}
    [compiled] = compiler.parse_output(json.dumps({"rules": [rule]}), [text])
    assert (compiled["then"]["freeze"], compiled["stop"]) == (False, False)


def test_group_written_as_a_leaf_is_repaired_and_fences_tolerated():
    text = "If it is not the case that the amount is more than 1, hold it as mule activity and keep checking the rest."
    rule = {"n": 0, "when": {"fact": "not", "value": {"fact": "event.amount", "op": "gt", "value": 1}},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"}, "stop": False}
    [compiled] = compiler.parse_output("```json\n" + json.dumps({"rules": [rule]}) + "\n```", [text])
    assert compiled["when"] == {"not": {"fact": "event.amount", "op": "gt", "value": 1}}


def test_every_provider_failing_is_422_and_default_applies(monkeypatch):
    stub(monkeypatch, lambda model, texts: busy(503))

    async def go(client):
        begin = start(rules=RULESET)
        s = begin["session_id"]
        failed = (422, {"error": "COMPILATION_FAILED"})
        assert await post(client, begin) == failed
        assert await post(client, begin) == failed
        _, body = await post(client, transfer(s, 2, 10))
        assert (body["decision"], body["matched_rules"], body["facts"]) == ("HOLD", [], {})

    run(go)
