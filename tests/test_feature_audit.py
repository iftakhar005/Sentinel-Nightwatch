"""Every feature and built-in, checked through the API against the keyword table (Rule Language §2).

The table below is transcribed from the document, not read from app.features, so the two can disagree.
"""
from datetime import datetime
from typing import NamedTuple

import pytest

from tests.bank_night import NOW, Night, rule, ruleset, ts
from tests.helpers import run

pytestmark = pytest.mark.usefixtures("injected")

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
T, CASH, CARD, BILL, LOGIN = "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN"


class Row(NamedTuple):
    agg: str  # count | distinct | sum | max | last | since
    types: tuple
    key: str  # account | customer | card | device | payee
    minutes: int | None = None  # None: all night
    current: bool = False
    past: dict = {}  # what a past event needs in order to qualify
    field: str | None = None  # the event argument that distinct / last read


FAILED = {"success": False}
TABLE = {
    "f.agents_90m": Row("distinct", (CASH,), "account", 90, True, field="agent"),
    "f.bills_20m": Row("count", (BILL,), "account", 20),
    "f.card_30m": Row("count", (CARD,), "card", 30),
    "f.card_cnt_5m": Row("count", (CARD,), "card", 5),
    "f.card_count_10m": Row("count", (CARD,), "card", 10),
    "f.card_max_120m": Row("max", (CARD,), "card", 120, True),
    "f.card_max_30m": Row("max", (CARD,), "card", 30),
    "f.card_txn_15m": Row("count", (CARD,), "card", 15),
    "f.cash_count_60m": Row("count", (CASH,), "customer", 60),
    "f.cash_max_45m": Row("max", (CASH,), "account", 45),
    "f.cashouts_10m": Row("count", (CASH,), "account", 10),
    "f.cp_senders_30m": Row("distinct", (T,), "payee", 30, True, field="account"),
    "f.cust_amt_60m": Row("sum", (T,), "customer", 60),  # logins carry no amount, so they are skipped
    "f.dev_big_60m": Row("count", (T,), "device", 60, past={"amount": 10000}),  # cash-outs carry no device
    "f.dev_fail_30m": Row("count", (LOGIN,), "device", 30, past=FAILED),
    "f.dev_people_60m": Row("distinct", (LOGIN, T), "device", 60, field="customer"),
    "f.devices_60m": Row("distinct", (LOGIN,), "customer", 60, field="device"),
    "f.failed_25m": Row("count", (LOGIN,), "customer", 25, past=FAILED),
    **{f"f.failed_logins_{n}m": Row("count", (LOGIN,), "customer", n, past=FAILED) for n in (20, 30, 45, 60)},
    "f.last_memo": Row("last", (T,), "account", past={"memo": "rent"}, field="memo"),
    "f.last_out_memo": Row("last", (T, CASH), "account", past={"memo": "rent"}, field="memo"),
    "f.last_reset_method": Row("last", ("PASSWORD_RESET",), "customer", field="method"),
    "f.mins_since_device_change": Row("since", ("DEVICE_CHANGE",), "customer"),
    "f.mins_since_fail": Row("since", (LOGIN,), "customer", past=FAILED),
    "f.mins_since_login": Row("since", (LOGIN,), "customer", past={"success": True}),
    "f.mins_since_out": Row("since", OUT, "account"),
    "f.mins_since_reset": Row("since", ("PASSWORD_RESET",), "customer"),
    "f.mins_since_sim_swap": Row("since", ("SIM_SWAP",), "customer"),
    "f.new_device": Row("last", ("DEVICE_CHANGE",), "customer", field="new_device"),
    "f.out_cnt_60m": Row("count", OUT, "account", 60),
    **{f"f.out_count_{n}m": Row("count", OUT, "account", n) for n in (10, 15, 20, 25, 30)},
    "f.out_new_sum_90m": Row("sum", (T,), "account", 90),
    "f.out_sum_30m_inc": Row("sum", OUT, "account", 30, True),
    **{f"f.out_sum_{n}m": Row("sum", OUT, "account", n) for n in (15, 30, 60, 90)},
    "f.payers_60m": Row("distinct", (T,), "payee", 60, field="account"),
    "f.senders_15m": Row("distinct", (T,), "payee", 15, True, field="account"),
    "f.senders_to_cp_60m": Row("distinct", (T,), "payee", 60, True, field="account"),
    "f.small_card_10m": Row("count", (CARD,), "card", 10, past={"amount": 100}),
    "f.tr_max_60m": Row("max", (T,), "account", 60),
}

OTHER_KEY = {"account": {"account": "A-2"}, "customer": {"customer": "C-2"}, "card": {"card": "CD-2"},
             "device": {"device": "D-2"}, "payee": {"payee": "X-8"}}
# Event types that carry each key, and money-out types that do not (the current event may be one).
CARRIERS = {"account": (T, CASH, CARD, BILL, "SALARY_CREDIT", "REMITTANCE_IN"),
            "customer": (T, CASH, CARD, BILL, "SALARY_CREDIT", LOGIN, "PASSWORD_RESET", "DEVICE_CHANGE",
                         "SIM_SWAP", "BENEFICIARY_ADD"),
            "card": (CARD,), "device": (T, LOGIN, "PASSWORD_RESET"), "payee": (T,)}
LACKING = {"card": (T, CASH, BILL), "device": (CASH, CARD, BILL), "payee": (CASH, CARD, BILL)}
VALUES = {"agent": ("AG-1", "AG-2"), "account": ("A-1", "A-2"), "customer": ("C-1", "C-2"),
          "device": ("D-7", "D-8"), "memo": ("rent", "gift"), "method": ("SMS_OTP", "CALL_CENTER"),
          "new_device": ("D-NEW", "D-B")}


def current_type(row: Row) -> str:
    """The money-out event that asks: one the feature counts if it can, else a transfer."""
    return next((k for k in row.types if k in OUT), T)


def facts_after(names, past, current=None, current_fields=None):
    """Send the past events [(type, seconds before now, fields)], then one money-out event; return its facts."""
    result = {}

    async def go(client):
        n = Night(client)
        reading = {"any": [{"fact": name, "op": "is_missing"} for name in names]}
        await n.start(ruleset(rule("R", reading)))
        for kind, before, fields in past:
            await n.event(kind, ts(before), **fields)
        body = await n.event(current or T, **(current_fields or {}))
        result.update(body["facts"])

    run(go)
    return result


def value_of(name, past, current=None, current_fields=None):
    return facts_after([name], past, current, current_fields)[name]


def empty(row: Row):
    return 0 if row.agg in ("count", "distinct", "sum") else None


def of_one(row: Row, fields: dict, before: int):
    """The value when exactly one event counts."""
    amount = fields.get("amount", 700)
    return {"count": 1, "distinct": 1, "sum": amount, "max": amount, "since": before // 60,
            "last": fields.get(row.field, VALUES.get(row.field, ("",))[0])}[row.agg]


def combined(row: Row, past_fields: dict, before: int, now_counts: bool, now_fields: dict):
    """One past event, plus the current one where the table says it counts."""
    if not now_counts:
        return of_one(row, past_fields, before)
    amounts = [past_fields.get("amount", 700), now_fields.get("amount", 700)]
    if row.agg == "sum":
        return sum(amounts)
    if row.agg == "max":
        return max(amounts)
    default = VALUES[row.field][0]
    return len({past_fields.get(row.field, default), now_fields.get(row.field, default)})


def test_the_table_is_complete():
    from app.features import FEATURES
    assert len(TABLE) == 49 and set(TABLE) == set(FEATURES)


@pytest.mark.parametrize("name", TABLE)
def test_with_no_history(name):
    """Empty is 0 for counts, sums and distincts, null otherwise; the current event counts only where said."""
    row = TABLE[name]
    kind = current_type(row)
    if row.current:
        alone = {"sum": 700, "max": 700, "distinct": 1}[row.agg]
        assert value_of(name, [], kind) == alone
    else:
        # A current event that would qualify if it were a past one must still not count.
        assert value_of(name, [], kind, row.past) == empty(row)


@pytest.mark.parametrize("name", TABLE)
def test_every_counted_type_and_the_edge_of_the_window(name):
    row = TABLE[name]
    kind = current_type(row)
    edge = row.minutes * 60 if row.minutes else 5 * 3600
    # A big card or cash amount makes max distinguishable from the current event's 700.
    past = {**row.past, **({"amount": 900} if row.agg == "max" else {})}
    if row.agg == "distinct" and row.current:
        past[row.field] = VALUES[row.field][1]
    now_counts = row.current and kind in row.types
    for counted in row.types:
        got = value_of(name, [(counted, edge, past)], kind)
        assert got == combined(row, past, edge, now_counts, {}), f"{counted} at exactly t-{edge}s"
    if row.minutes:
        alone = value_of(name, [], kind)
        assert value_of(name, [(row.types[0], edge + 1, past)], kind) == alone, "one second too old"


@pytest.mark.parametrize("name", TABLE)
def test_another_key_or_another_type_is_ignored(name):
    row = TABLE[name]
    kind = current_type(row)
    alone = value_of(name, [], kind)
    other = {**row.past, **OTHER_KEY[row.key]}
    if row.key == "account":
        other["customer"] = "C-2"  # account A-2 belongs to customer C-2
    assert value_of(name, [(row.types[0], 60, other)], kind) == alone, f"different {row.key}"
    wrong = [k for k in CARRIERS[row.key] if k not in row.types]
    if wrong:
        # Same key, amounts and flags that would qualify, but not a counted type.
        past = [(k, 60, {**row.past, "success": row.past.get("success", False)}) for k in wrong]
        assert value_of(name, past, kind) == alone, f"types {wrong}"


@pytest.mark.parametrize("name,kind", [(n, k) for n, r in TABLE.items() for k in LACKING.get(r.key, ())])
def test_current_event_without_the_key_is_null(name, kind):
    row = TABLE[name]
    assert value_of(name, [(row.types[0], 60, row.past)], kind) is None


@pytest.mark.parametrize("name", [n for n, r in TABLE.items() if r.agg == "distinct"])
def test_distinct_counts_values_not_events(name):
    row = TABLE[name]
    kind, source = current_type(row), row.types[-1]
    first, second = VALUES[row.field]
    # A current event that counts carries the first value, so it adds nothing new.
    twice = [(source, 120, {row.field: first}), (source, 60, {row.field: first})]
    assert value_of(name, twice, kind) == 1
    different = [(source, 120, {row.field: first}), (source, 60, {row.field: second})]
    assert value_of(name, different, kind) == 2


@pytest.mark.parametrize("name", [n for n, r in TABLE.items() if r.agg in ("last", "since")])
def test_the_latest_earlier_event_wins(name):
    row = TABLE[name]
    old, new = {**row.past}, {**row.past}
    if row.agg == "last":
        old[row.field], new[row.field] = VALUES[row.field]
    got = value_of(name, [(row.types[0], 600, old), (row.types[-1], 119, new)])
    assert got == (new[row.field] if row.agg == "last" else 1)  # 119 seconds is 1 whole minute


@pytest.mark.parametrize("name", ["f.last_memo", "f.last_out_memo"])
def test_a_latest_event_without_a_memo_gives_null_not_an_older_memo(name):
    assert value_of(name, [(T, 600, {"memo": "rent"}), (T, 60, {})]) is None


@pytest.mark.parametrize("name,kind,fields,expected", [
    ("f.failed_25m", LOGIN, {"success": True}, 0),
    ("f.dev_fail_30m", LOGIN, {"success": True}, 0),
    *[(f"f.failed_logins_{n}m", LOGIN, {"success": True}, 0) for n in (20, 30, 45, 60)],
    ("f.mins_since_fail", LOGIN, {"success": True}, None),
    ("f.mins_since_login", LOGIN, {"success": False}, None),
    ("f.dev_big_60m", T, {"amount": 9999}, 0),
    ("f.dev_big_60m", CASH, {"amount": 50000}, 0),
    ("f.small_card_10m", CARD, {"amount": 101}, 0),
    ("f.out_new_sum_90m", T, {"first_seen": "2026-01-01"}, 0),
])
def test_filtered_events_do_not_count(name, kind, fields, expected):
    assert value_of(name, [(kind, 60, fields)], current_type(TABLE[name])) == expected


def test_cust_amt_adds_transfers_only_of_that_customer():
    past = [(T, 60, {"amount": 5}), (LOGIN, 60, {}), (CASH, 60, {"amount": 50}), (T, 60, {"amount": 7})]
    assert value_of("f.cust_amt_60m", past) == 12


@pytest.mark.parametrize("kind,geo,expected", [
    (T, "Rajshahi", True), (T, "rajshahi", False), (CASH, "Dhaka", False), (CASH, "Rajshahi", True),
    (CARD, "Rajshahi", None), (BILL, "Rajshahi", None),
])
def test_geo_is_home(kind, geo, expected):
    assert value_of("txn.geo_is_home", [], kind, {"geo": geo}) is expected


@pytest.mark.parametrize("at,first_seen,days", [
    ("2026-12-11T00:00:10+06:00", "2026-12-10", 1),  # ten seconds after midnight is already the next day
    ("2026-12-11T23:59:59+06:00", "2026-12-11", 0),
    ("2026-12-11T01:00:00+06:00", "2026-11-30", 11),
    ("2027-01-01T00:00:00+06:00", "2026-01-01", 365),
    ("2026-12-11T01:00:00+06:00", None, None),
])
def test_first_seen_days_counts_calendar_days(at, first_seen, days):
    result = {}

    async def go(client):
        n = Night(client)
        await n.start(ruleset(rule("R", {"fact": "counterparty.first_seen_days", "op": "is_missing"})))
        result.update((await n.event(T, at, first_seen=first_seen))["facts"])

    run(go)
    assert result == {"counterparty.first_seen_days": days}


@pytest.mark.parametrize("amount,average,percent", [
    (299, 30000, 0), (300, 30000, 1), (29999, 30000, 99), (30000, 30000, 100), (1, 3, 33), (7, 0, 700),
])
def test_amount_pct_of_monthly_average_rounds_down(amount, average, percent):
    got = value_of("txn.amount_pct_of_monthly_avg", [], T, {"amount": amount, "avg": average})
    assert (got, type(got)) == (percent, int)


ADD = "BENEFICIARY_ADD"


@pytest.mark.parametrize("past,expected", [
    ([], None),
    ([(ADD, 0, {})], 0),
    ([(ADD, 119, {})], 1),
    ([(ADD, 3600, {}), (ADD, 60, {})], 1),  # the latest add
    ([(ADD, 5 * 3600, {})], 300),
    ([(ADD, 60, {"payee": "X-8"})], None),
    ([(ADD, 60, {"customer": "C-2"})], None),
])
def test_mins_since_beneficiary_add(past, expected):
    assert value_of("counterparty.mins_since_beneficiary_add", past) == expected


@pytest.mark.parametrize("kind", [CASH, CARD, BILL])
def test_counterparty_facts_are_null_off_transfers(kind):
    names = ["counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
             "counterparty.mins_since_beneficiary_add"]
    assert facts_after(names, [(ADD, 60, {})], kind) == dict.fromkeys(names)


def test_balance_hour_and_is_new():
    names = ["account.balance", "txn.hour", "counterparty.is_new"]
    got = facts_after(names, [(BILL, 60, {"amount": 400})])
    assert got == {"account.balance": 10**12 - 400, "txn.hour": datetime.fromisoformat(NOW.isoformat()).hour,
                   "counterparty.is_new": True}
    assert value_of("counterparty.is_new", [], T, {"first_seen": "2026-01-01"}) is False
