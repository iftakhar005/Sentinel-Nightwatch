#!/usr/bin/env python3
"""Run the confusable-keyword rules on every model in the pool, and drop the ones that fail.

This spends free-tier quota, so nothing is sent without --live.

    python tools/check_compiler.py                   # say what would be tested, send nothing
    python tools/check_compiler.py --live            # models with no verdict yet, one call each
    python tools/check_compiler.py groq --live       # only models whose name contains "groq"
    python tools/check_compiler.py --retest --live   # also models already judged
    python tools/check_compiler.py --more --live     # include the extra rules

Reads keys from .env. Results are saved to app/model_verdicts.json; commit that file.
A model is "fail" if it gets any rule wrong. A preferred provider's model that gets all of them right within
4 seconds is "first": it is asked before the free tiers. Otherwise time is only reported.
A model that cannot be reached (quota, outage) keeps its earlier verdict.
"""
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from app import compiler, providers  # noqa: E402
from tests.rule_cases import CONFUSABLE, MORE, same  # noqa: E402

load_dotenv(ROOT / ".env")
FAST_S = 4.0


async def check(entry, cases) -> tuple[str, str]:
    """(verdict or "unreachable", description)"""
    texts = [text for text, _ in cases]
    began = time.monotonic()
    try:
        output = await providers.call(entry, texts, timeout=20.0)
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", "")
        return "unreachable", f"{type(error).__name__} {status}"
    took = time.monotonic() - began
    wrong = []
    for number, ((_, expected), got) in enumerate(zip(cases, compiler.parse_output(output, texts)), 1):
        if got is None or not same(got, expected):
            wrong.append(number)
            print(f"    rule {number} {'rejected' if got is None else 'wrong'}: expected "
                  f"{json.dumps(expected['when'], ensure_ascii=False)}"
                  + ("" if got is None else f"\n      got {json.dumps(got, ensure_ascii=False)}"))
    slow = " (over the 6s budget)" if took > compiler.BUDGET_S else ""
    if wrong:
        verdict = "fail"
    else:
        verdict = "first" if providers.PROVIDERS[entry.provider].preferred and took <= FAST_S else "pass"
    return verdict, f"{len(cases) - len(wrong)}/{len(cases)} right in {took:.1f}s{slow}"


async def main():
    logging.basicConfig(level=logging.ERROR)
    arguments = sys.argv[1:]
    cases = CONFUSABLE + (MORE if "--more" in arguments else [])
    wanted = [a for a in arguments if not a.startswith("--")]
    entries = [e for e in providers.pool(include_failed=True)
               if e.key == 0 and (not wanted or any(w in e.name for w in wanted))]  # a model once, not per key
    if not entries:
        sys.exit("no models: set a provider key in .env")
    verdicts = providers.verdicts()
    if "--retest" not in arguments:
        entries = [e for e in entries if e.name not in verdicts]
    if not entries:
        print("every model already has a verdict; add --retest to test again")
        return
    if "--live" not in arguments:
        print(f"would spend {len(entries)} call(s) of the daily quota on: {', '.join(e.name for e in entries)}")
        print("nothing sent; add --live to run")
        return
    for entry in entries:
        verdict, detail = await check(entry, cases)
        if verdict != "unreachable":
            verdicts[entry.name] = verdict
        print(f"{verdict:12} {entry.name}: {detail}", flush=True)
    providers.VERDICTS.write_text(json.dumps(verdicts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    models = [e.name for e in providers.pool() if e.key == 0]
    print("\npool now:", ", ".join(models))
    untested = [name for name in models if name not in verdicts]
    if untested:
        print("not yet tested:", ", ".join(untested))


if __name__ == "__main__":
    asyncio.run(main())
