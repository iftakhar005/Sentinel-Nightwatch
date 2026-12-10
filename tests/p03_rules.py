"""Hand-written compiled form of the Night 0 rules (Rule Language §1.7), used only by tests."""


def leaf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


ATO_02 = {
    "id": "R-ATO-02", "priority": 10, "enabled": True, "stop": True,
    "when": {"all": [
        leaf("f.mins_since_sim_swap", "lte", 60),
        leaf("counterparty.is_new", "eq", True),
        {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]},
    ]},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
}
ATO_03 = {
    "id": "R-ATO-03", "priority": 20, "enabled": True, "stop": False,
    "when": {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]},
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
}
BY_VERSION = {"R-1": [ATO_02], "R-2": [ATO_02, ATO_03]}


async def fake_compile(ruleset):
    return {"default": ruleset["default"], "rules": BY_VERSION.get(ruleset["version"], [])}
