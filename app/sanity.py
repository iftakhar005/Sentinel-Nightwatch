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


# The words around a number decide its operator (§1.7). "no more than" must be tried before "more than".
BEFORE = (("no more than", "lte"), ("more than", "gt"), ("less than", "lt"), ("at least", "gte"))
AFTER = re.compile(r"(?:\s+(?:taka|percent|minutes?|days?|times)(?:\s+(?:ago|old))?)?\s+or\s+(more|less)\b")
WINDOW_AFTER = re.compile(r"[- ]minutes?(?:\s+before\b|\s+(?:total|window|period)\b)")
WINDOW_BEFORE = re.compile(r"(?:\b(?:in|during|over|within) (?:the|that|those)(?: (?:past|last|previous|preceding))?"
                           r"|\b(?:past|last|previous|preceding))\s+$")
EXACT_OPS = {"eq", "neq", "in", "not_in"}


def numbers_said(text: str) -> tuple[dict, set, set]:
    """(number -> operators its wording asks for, numbers said bare, numbers naming a time window)."""
    words = QUOTED.sub(" ", text).lower()
    ops: dict[str, set] = {}
    bare, windows = set(), set()
    for match in DIGITS.finditer(words):
        number, before, after = match.group(), words[:match.start()], words[match.end():]
        lead = before.rstrip().rstrip("-").rstrip()
        said = next((op for phrase, op in BEFORE if lead.endswith(phrase)), None)
        if said is None and (tail := AFTER.match(after)):
            said = "gte" if tail.group(1) == "more" else "lte"
        if said:
            ops.setdefault(number, set()).add(said)
        elif WINDOW_AFTER.match(after) or (re.match(r"[- ]minutes?\b", after) and WINDOW_BEFORE.search(before)):
            windows.add(number)
        else:
            bare.add(number)
    return ops, bare, windows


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
    ops, bare, windows = numbers_said(text)
    strings, used, unknown, read = set(), set(), False, set()
    for fact, op, value in _leaves(when):
        window = set(DIGITS.findall(fact))
        if window - said:
            return f"{fact} has a number the text does not say"
        used |= window | DEFINED_BY.get(fact, set())
        unknown = unknown or fact not in KNOWN
        if windows and fact in FEATURES and window - windows:
            return f"{fact} has a window the text does not give"
        read |= window
        if "mins_since" in fact and type(value) is int:
            read.add(str(value))  # "swapped in the 30 minutes before" is minutes since, at most 30
        if op == "is_missing":
            continue
        for item in value if isinstance(value, list) else [value]:
            if type(item) is int:
                if str(abs(item)) not in said:
                    return f"number {item} is not in the text"
                number = str(abs(item))
                wanted = ops.get(number)
                if wanted and op not in wanted | (EXACT_OPS if number in bare else set()):
                    return f"{op} {item}: the text says {' or '.join(sorted(wanted))}"
                used.add(number)
            elif isinstance(item, str):
                if item not in quoted and item not in ENUMS:
                    return f"string {item!r} is not quoted in the text"
                strings.add(item)
                digits = set(DIGITS.findall(item))
                if item not in quoted and digits - said:  # e.g. age band 60+ for a rule that never says 60
                    return f"{item!r} has a number the text does not say"
                used |= digits
    if windows - read and not unknown:
        return f"nothing reads the {sorted(windows - read)} minute window"
    words = QUOTED.sub(" ", text).lower()
    for word, segment in SEGMENT_WORDS.items():
        if re.search(rf"\b{word}\b", words) and segment not in strings:
            return f"the text says {word} but the condition has no {segment}"
    if quoted - strings:
        return f"quoted {sorted(quoted - strings)} missing from the condition"
    if said - used and not unknown:
        return f"number {sorted(said - used)} from the text is unused"
    return None
