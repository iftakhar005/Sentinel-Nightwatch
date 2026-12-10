"""Free-tier LLM pool. Every provider speaks the OpenAI chat-completions API, so one client serves all.

GitHub Models is not here: GitHub retired it on 2026-07-30.
"""
import json
import os
from itertools import zip_longest
from pathlib import Path
from typing import NamedTuple

import httpx

from .prompt import SYSTEM, user_message


class Provider(NamedTuple):
    base_url: str
    key_env: str
    models: tuple
    preferred: bool = False  # its models may be marked "first" and asked before the free tiers
    max_tokens: int | None = None
    schemes: tuple = ("Bearer",)  # Authorization schemes, tried in order on 401


PROVIDERS = {
    # No default models until a key has listed them: set PUQ_MODELS.
    "puq": Provider("https://api.puq.ai/v1", "PUQ_API_KEY", (), preferred=True, max_tokens=4096,
                    schemes=("Bearer", "Token")),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", (
        "gemini-3.6-flash", "gemini-3.5-flash", "gemini-flash-lite-latest", "gemini-3.5-flash-lite")),
    "groq": Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY",
                     ("qwen/qwen3.8-27b", "openai/gpt-oss-120b")),
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                           ("google/gemma-4-31b-it:free", "meta/muse-ember-1.1:free")),
    "cerebras": Provider("https://api.cerebras.ai/v1", "CEREBRAS_API_KEY", ("gpt-oss-120b", "qwen-3.8-27b")),
}

# Written by tools/check_compiler.py. A model that failed the keyword tests leaves the pool.
VERDICTS = Path(__file__).with_name("model_verdicts.json")


class Entry(NamedTuple):
    provider: str
    model: str
    key: int = 0  # position in keys(provider); the key itself is never stored or logged

    @property
    def name(self) -> str:
        """The model, whichever key is used. Verdicts are per model."""
        return f"{self.provider}:{self.model}"

    @property
    def key_id(self) -> str:
        return f"{self.provider} key {self.key + 1}"

    @property
    def slot(self) -> str:
        """One quota bucket: a model on a key."""
        return f"{self.name} ({self.key_id})"


def keys(name: str) -> list[str]:
    """Keys from e.g. GEMINI_API_KEYS=k1,k2 and GEMINI_API_KEY, without repeats."""
    variable = PROVIDERS[name].key_env
    listed = f"{os.environ.get(variable + 'S', '')},{os.environ.get(variable, '')}"
    return list(dict.fromkeys(k.strip() for k in listed.split(",") if k.strip()))


def verdicts() -> dict:
    try:
        return json.loads(VERDICTS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def tiers(include_failed: bool = False) -> tuple[list[Entry], list[Entry]]:
    """(entries asked first, in fixed order; the rest, with providers taking turns).

    Within a provider the models change fastest, so a busy model is not retried straight away on another key.
    """
    judged = verdicts()
    failed = set() if include_failed else {n for n, v in judged.items() if v == "fail"}
    first, per_provider = [], []
    for name, provider in PROVIDERS.items():
        count = len(keys(name))
        if not count:
            continue
        override = os.environ.get(f"{name.upper()}_MODELS")
        models = [m.strip() for m in override.split(",") if m.strip()] if override else provider.models
        entries = [Entry(name, m, k) for k in range(count) for m in models]
        entries = [e for e in entries if e.name not in failed]
        first += [e for e in entries if judged.get(e.name) == "first"]
        per_provider.append([e for e in entries if judged.get(e.name) != "first"])
    return first, [entry for group in zip_longest(*per_provider) for entry in group if entry]


def pool(include_failed: bool = False) -> list[Entry]:
    """Every usable (model, key) of every provider that has a key."""
    first, rest = tiers(include_failed)
    return first + rest


def _reasoning(entry: Entry) -> dict:
    """Keep reasoning short: the whole compile has 6 seconds."""
    if "gpt-5" in entry.model:
        return {"reasoning_effort": "low"}
    if "gemini" in entry.model:
        low = any(v in entry.model for v in ("3.7", "3.8"))  # these reject "minimal"
        return {"reasoning_effort": "low" if low else "minimal"}
    if "gpt-oss" in entry.model:
        return {"reasoning_effort": "low"}
    if "qwen" in entry.model:
        return {"reasoning_effort": "none"}
    return {}


async def call(entry: Entry, texts: list[str], timeout: float = 6.0) -> str:
    provider = PROVIDERS[entry.provider]
    payload = {
        "model": entry.model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user_message(texts)}],
    }
    if provider.max_tokens:
        payload["max_tokens"] = provider.max_tokens
    body = {**payload, **_reasoning(entry)}
    key = keys(entry.provider)[entry.key]
    url = provider.base_url + "/chat/completions"
    async with httpx.AsyncClient(timeout=timeout) as client:
        for scheme in provider.schemes:
            headers = {"Authorization": f"{scheme} {key}"}
            response = await client.post(url, json=body, headers=headers)
            if response.status_code != 401:
                break
        if response.status_code == 400:  # a parameter this model does not take
            plain = dict(payload)
            if "temperature" in response.text:
                del plain["temperature"]
            if "max_completion_tokens" in response.text and "max_tokens" in plain:
                plain["max_completion_tokens"] = plain.pop("max_tokens")
            if plain != body:
                response = await client.post(url, json=plain, headers=headers)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"] or ""
