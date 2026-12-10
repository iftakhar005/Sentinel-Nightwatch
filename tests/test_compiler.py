"""Compiler behaviour with the providers stubbed out: no key or network needed."""
import asyncio
import json

import httpx
import pytest

import app.compiler as compiler
from app import sanity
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


@pytest.mark.parametrize("count,sizes", [(6, [6]), (7, [3, 4]), (15, [5, 5, 5]), (17, [5, 6, 6])])
def test_a_long_ruleset_is_split_into_calls_made_side_by_side(monkeypatch, count, sizes):
    texts = [f"If the amount is at least {100 + i} Taka, hold it as mule activity and keep checking the rest."
             for i in range(count)]
    asked, running = [], []

    async def fake(entry, wanted, timeout=6.0):
        asked.append(len(wanted))
        running.append(1)
        await asyncio.sleep(0.01)
        assert len(running) == len(sizes)  # all in flight together
        return json.dumps({"rules": [{
            "n": n, "when": {"fact": "event.amount", "op": "gte", "value": int(t.split("at least ")[1].split()[0])},
            "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY"}, "stop": False} for n, t in enumerate(wanted)]})

    monkeypatch.setattr(providers, "call", fake)
    rules = [{"id": f"R{i}", "priority": i, "enabled": True, "text": t} for i, t in enumerate(texts)]
    result = asyncio.run(compiler.compile_ruleset({**RULESET, "rules": rules}))
    assert sorted(asked) == sizes
    assert [r["when"]["value"] for r in result["rules"]] == [100 + i for i in range(count)]


def test_elderly_must_be_the_segment_not_the_age_band():
    text = "Hold it with no fraud reason and keep checking the rest for elderly customers."
    segment = {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}
    age = {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    assert sanity.problem(text, segment) is None
    assert sanity.problem(text, age) is not None


def test_a_backup_model_is_never_asked_first(monkeypatch, tmp_path):
    verdicts = tmp_path / "v.json"
    verdicts.write_text('{"gemini:a": "backup"}')
    monkeypatch.setattr(providers, "VERDICTS", verdicts)
    monkeypatch.setattr(compiler, "_turn", iter(range(10)))
    compiler._resting.clear()
    assert [[e.model for e in compiler.candidates()] for _ in range(3)] == [["b", "a"]] * 3
    verdicts.write_text('{"gemini:a": "backup", "gemini:b": "backup"}')
    assert sorted(e.model for e in compiler.candidates()) == ["a", "b"]  # still used if there is nothing else


def test_a_429_moves_on_at_once_and_other_batches_skip_that_slot_for_a_minute(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEYS", "k1,k2")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    compiler._resting.clear()
    a1, b1, a2 = providers.Entry("gemini", "a", 0), providers.Entry("gemini", "b", 0), providers.Entry("gemini", "a", 1)
    monkeypatch.setattr(compiler, "candidates", lambda: [a1, b1, a2])
    asked = []

    async def fake(entry, wanted, timeout=6.0):
        asked.append(entry)
        if entry == a1:
            compiler._resting[b1.slot] = compiler.time.monotonic() + 60  # another batch got a 429 on b1
            raise busy(429)
        return answer(wanted)

    monkeypatch.setattr(providers, "call", fake)
    began = compiler.time.monotonic()
    asyncio.run(compiler.compile_ruleset(RULESET))
    assert asked == [a1, a2]  # not a1 again, not the resting b1, and no waiting
    assert compiler.time.monotonic() - began < 1
    assert 55 < compiler._resting[a1.slot] - compiler.time.monotonic() <= 60
    assert not compiler.resting(a2)  # the same model on the other key stays usable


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
