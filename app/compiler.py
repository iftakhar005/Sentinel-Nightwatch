"""English ruleset -> compiled rules (stub: no rules; the LLM compiler replaces this)."""


class CompileError(Exception):
    pass


async def compile_ruleset(ruleset: dict) -> dict:
    return {"default": ruleset["default"], "rules": []}
