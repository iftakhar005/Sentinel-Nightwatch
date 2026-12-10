"""Every fact and feature of the keyword table (Rule Language §2). Missing is None."""
from datetime import date, datetime
from typing import NamedTuple

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
TRANSFER, CASHOUT, CARD, BILL, LOGIN = "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN"

EVENT_FIELDS = frozenset("event." + path for path in """
    type amount account_id customer.id customer.segment customer.age_band customer.account_age_days
    customer.last_active_days customer.avg_monthly_out customer.home_geo geo device_id rail memo
    counterparty.account_id counterparty.bank counterparty.name counterparty.first_seen agent_id card_id
    merchant.id merchant.category merchant.country entry_mode biller_category source source_country success
    old_device_id new_device_id method beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict
""".split())


def get(event: dict, path: str):
    value = event
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def epoch(event: dict) -> int:
    return int(datetime.fromisoformat(event["ts"]).timestamp())


class Feature(NamedTuple):
    agg: str  # count | distinct | sum | max | last | since
    types: tuple
    key: str  # path that must equal the current event's value
    window: int | None = None  # minutes; None means all night
    current: bool = False  # does the current event count
    field: str | None = None  # path aggregated by distinct / last
    where: object = None  # filter on the counted event


def _failed(e):
    return e.get("success") is False


ACCOUNT, CUSTOMER, CARD_KEY, DEVICE, PAYEE = (
    "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id")

FEATURES: dict[str, Feature] = {
    "f.agents_90m": Feature("distinct", (CASHOUT,), ACCOUNT, 90, True, "agent_id"),
    "f.bills_20m": Feature("count", (BILL,), ACCOUNT, 20),
    "f.card_30m": Feature("count", (CARD,), CARD_KEY, 30),
    "f.card_cnt_5m": Feature("count", (CARD,), CARD_KEY, 5),
    "f.card_count_10m": Feature("count", (CARD,), CARD_KEY, 10),
    "f.card_max_120m": Feature("max", (CARD,), CARD_KEY, 120, True),
    "f.card_max_30m": Feature("max", (CARD,), CARD_KEY, 30),
    "f.card_txn_15m": Feature("count", (CARD,), CARD_KEY, 15),
    "f.cash_count_60m": Feature("count", (CASHOUT,), CUSTOMER, 60),
    "f.cash_max_45m": Feature("max", (CASHOUT,), ACCOUNT, 45),
    "f.cashouts_10m": Feature("count", (CASHOUT,), ACCOUNT, 10),
    "f.cp_senders_30m": Feature("distinct", (TRANSFER,), PAYEE, 30, True, "account_id"),
    "f.cust_amt_60m": Feature("sum", (TRANSFER, LOGIN), CUSTOMER, 60),
    "f.dev_big_60m": Feature("count", (TRANSFER, CASHOUT), DEVICE, 60,
                             where=lambda e: e["amount"] >= 10000),
    "f.dev_fail_30m": Feature("count", (LOGIN,), DEVICE, 30, where=_failed),
    "f.dev_people_60m": Feature("distinct", (LOGIN, TRANSFER), DEVICE, 60, field="customer.id"),
    "f.devices_60m": Feature("distinct", (LOGIN,), CUSTOMER, 60, field="device_id"),
    "f.failed_25m": Feature("count", (LOGIN,), CUSTOMER, 25, where=_failed),
    "f.last_memo": Feature("last", (TRANSFER,), ACCOUNT, field="memo"),
    "f.last_out_memo": Feature("last", (TRANSFER, CASHOUT), ACCOUNT, field="memo"),
    "f.last_reset_method": Feature("last", ("PASSWORD_RESET",), CUSTOMER, field="method"),
    "f.mins_since_device_change": Feature("since", ("DEVICE_CHANGE",), CUSTOMER),
    "f.mins_since_fail": Feature("since", (LOGIN,), CUSTOMER, where=_failed),
    "f.mins_since_login": Feature("since", (LOGIN,), CUSTOMER, where=lambda e: e.get("success") is True),
    "f.mins_since_out": Feature("since", OUT, ACCOUNT),
    "f.mins_since_reset": Feature("since", ("PASSWORD_RESET",), CUSTOMER),
    "f.mins_since_sim_swap": Feature("since", ("SIM_SWAP",), CUSTOMER),
    "f.new_device": Feature("last", ("DEVICE_CHANGE",), CUSTOMER, field="new_device_id"),
    "f.out_cnt_60m": Feature("count", OUT, ACCOUNT, 60),
    "f.out_new_sum_90m": Feature("sum", (TRANSFER,), ACCOUNT, 90,
                                 where=lambda e: e["counterparty"]["first_seen"] is None),
    "f.out_sum_30m_inc": Feature("sum", OUT, ACCOUNT, 30, True),
    "f.payers_60m": Feature("distinct", (TRANSFER,), PAYEE, 60, field="account_id"),
    "f.senders_15m": Feature("distinct", (TRANSFER,), PAYEE, 15, True, "account_id"),
    "f.senders_to_cp_60m": Feature("distinct", (TRANSFER,), PAYEE, 60, True, "account_id"),
    "f.small_card_10m": Feature("count", (CARD,), CARD_KEY, 10, where=lambda e: e["amount"] <= 100),
    "f.tr_max_60m": Feature("max", (TRANSFER,), ACCOUNT, 60),
    **{f"f.failed_logins_{n}m": Feature("count", (LOGIN,), CUSTOMER, n, where=_failed) for n in (20, 30, 45, 60)},
    **{f"f.out_count_{n}m": Feature("count", OUT, ACCOUNT, n) for n in (10, 15, 20, 25, 30)},
    **{f"f.out_sum_{n}m": Feature("sum", OUT, ACCOUNT, n) for n in (15, 30, 60, 90)},
}


def feature(spec: Feature, event: dict, history: list):
    key = get(event, spec.key)
    if key is None:
        return None
    now = epoch(event)

    def qualifies(e):
        return (e["type"] in spec.types and get(e, spec.key) == key
                and (spec.where is None or spec.where(e)))

    start = None if spec.window is None else now - spec.window * 60
    matches = [e for e in history if qualifies(e) and (start is None or start <= epoch(e) <= now)]
    if spec.current and qualifies(event):
        matches.append(event)

    if spec.agg == "count":
        return len(matches)
    if spec.agg == "sum":
        return sum(e.get("amount") or 0 for e in matches)
    if spec.agg == "distinct":
        values = (get(e, spec.field) for e in matches)
        return len({(type(v), v) for v in values if v is not None})
    if not matches:
        return None
    if spec.agg == "max":
        return max(e["amount"] for e in matches)
    if spec.agg == "last":
        return get(matches[-1], spec.field)
    return (now - epoch(matches[-1])) // 60  # since


def _transfer_only(fn):
    return lambda event, bank: fn(event, bank) if event["type"] == TRANSFER else None


def _first_seen_days(event, bank):
    first = event["counterparty"]["first_seen"]
    if first is None:
        return None
    return (date.fromisoformat(event["ts"][:10]) - date.fromisoformat(first)).days


def _mins_since_beneficiary_add(event, bank):
    payee, customer = event["counterparty"]["account_id"], event["customer"]["id"]
    for past in reversed(bank.history):
        if (past["type"] == "BENEFICIARY_ADD" and past["customer"]["id"] == customer
                and past["beneficiary"]["account_id"] == payee):
            return (epoch(event) - epoch(past)) // 60
    return None


def _geo_is_home(event, bank):
    geo = event.get("geo")
    return None if geo is None else geo == event["customer"]["home_geo"]


# Built-in facts are only ever asked for money-out events (the only ones that reach the rules).
BUILTINS = {
    "account.balance": lambda e, bank: bank.balances[e["account_id"]],
    "txn.hour": lambda e, bank: int(e["ts"][11:13]),
    "txn.geo_is_home": _geo_is_home,
    "txn.amount_pct_of_monthly_avg":
        lambda e, bank: e["amount"] * 100 // max(1, e["customer"]["avg_monthly_out"]),
    "counterparty.is_new": _transfer_only(lambda e, bank: e["counterparty"]["first_seen"] is None),
    "counterparty.first_seen_days": _transfer_only(_first_seen_days),
    "counterparty.confirmed_fraud":
        _transfer_only(lambda e, bank: e["counterparty"]["account_id"] in bank.fraud_payees),
    "counterparty.mins_since_beneficiary_add": _transfer_only(_mins_since_beneficiary_add),
}


def is_echoed(name: str) -> bool:
    """facts in the response: features and built-ins only, never event.* or unknown names."""
    return name in FEATURES or name in BUILTINS


def fact(name: str, event: dict, bank):
    if name in FEATURES:
        return feature(FEATURES[name], event, bank.history)
    if name in BUILTINS:
        return BUILTINS[name](event, bank)
    if name in EVENT_FIELDS:
        return get(event, name[len("event."):])
    return None  # not in the keyword table
