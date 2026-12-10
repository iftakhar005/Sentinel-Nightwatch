"""Does a compiled rule agree with the numbers and quoted words of its own text? (§1.7 conventions)"""
import re

from .features import BUILTINS, EVENT_FIELDS, FEATURES

QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”')
DIGITS = re.compile(r"[0-9]+")
KNOWN = frozenset(FEATURES) | frozenset(BUILTINS) | EVENT_FIELDS
# Numbers that belong to a feature's definition, so the text says them but no leaf carries them.
DEFINED_BY = {"f.dev_big_60m": {"10000"}, "f.small_card_10m": {"100"}}
ENUMS = frozenset("""
    STUDENT SALARIED BUSINESS ELDERLY EXPAT_FAMILY GENERAL 18-25 26-35 36-45 46-59 60+ NPSB BEFTN RTGS INTERNAL
    ONLINE POS FRAUD LEGIT LOGIN DEVICE_CHANGE SIM_SWAP PASSWORD_RESET BENEFICIARY_ADD TRANSFER MFS_CASHOUT
    CARD_TXN BILL_PAY SALARY_CREDIT REMITTANCE_IN ANALYST_VERDICT
""".split())
# A kind of customer said in words must come out as that segment, not as something like it.
SEGMENT_WORDS = {"elderly": "ELDERLY", "student": "STUDENT", "salaried": "SALARIED"}


def says_freeze(text: str) -> bool:
    """The desk always uses the word itself. Quoted values are data, so they don't count."""
    return re.search(r"\b(freez|froz)", QUOTED.sub(" ", text).lower()) is not None


def said_stop(text: str) -> bool | None:
    said = QUOTED.sub(" ", text).lower()
    if "keep checking" in said:
        return False
    return True if "further rules" in said else None


def _leaves(node: dict):
    if "all" in node or "any" in node:
        for child in node.get("all", node.get("any")):
            yield from _leaves(child)
    elif "not" in node:
        yield from _leaves(node["not"])
    else:
        yield node["fact"], node["op"], node["value"]


def problem(text: str, when: dict) -> str | None:
    """Why this condition cannot be what the text says, or None."""
    quoted = {a or b for a, b in QUOTED.findall(text)}
    said = set(DIGITS.findall(QUOTED.sub(" ", text)))
    strings, used, unknown = set(), set(), False
    for fact, op, value in _leaves(when):
        window = set(DIGITS.findall(fact))
        if window - said:
            return f"{fact} has a number the text does not say"
        used |= window | DEFINED_BY.get(fact, set())
        unknown = unknown or fact not in KNOWN
        if op == "is_missing":
            continue
        for item in value if isinstance(value, list) else [value]:
            if type(item) is int:
                if str(abs(item)) not in said:
                    return f"number {item} is not in the text"
                used.add(str(abs(item)))
            elif isinstance(item, str):
                if item not in quoted and item not in ENUMS:
                    return f"string {item!r} is not quoted in the text"
                strings.add(item)
                digits = set(DIGITS.findall(item))
                if item not in quoted and digits - said:  # e.g. age band 60+ for a rule that never says 60
                    return f"{item!r} has a number the text does not say"
                used |= digits
    words = QUOTED.sub(" ", text).lower()
    for word, segment in SEGMENT_WORDS.items():
        if re.search(rf"\b{word}\b", words) and segment not in strings:
            return f"the text says {word} but the condition has no {segment}"
    if quoted - strings:
        return f"quoted {sorted(quoted - strings)} missing from the condition"
    if said - used and not unknown:
        return f"number {sorted(said - used)} from the text is unused"
    return None
