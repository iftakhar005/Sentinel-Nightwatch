"""Desk-style rules with hand-written compiled answers. Used by the tests and tools/check_compiler.py."""
import json

from app.features import BUILTINS, EVENT_FIELDS, FEATURES

KNOWN = set(FEATURES) | set(BUILTINS) | EVENT_FIELDS


def L(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def ALL(*c):
    return {"all": list(c)}


def ANY(*c):
    return {"any": list(c)}


def NOT(c):
    return {"not": c}


def R(when, decision, reason, stop, freeze=False):
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


OUT4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"

MORE = [
    ("Hold it for the analysts as mule activity and keep checking the rest, if at least 3 different accounts, "
     "counting this one, have sent transfers to the same payee account in the 60 minutes before this event.",
     R(L("f.senders_to_cp_60m", "gte", 3), "HOLD", "MULE_ACTIVITY", False)),
    ("When more than 2 different accounts other than counting the present event have made transfers to this payee "
     "account in the past 60 minutes, not including this one, decline it as mule activity and don't check any "
     "further rules.",
     R(L("f.payers_60m", "gt", 2), "DECLINE", "MULE_ACTIVITY", True)),
    (f"If the money sent out of this account by {OUT4} in the 30 minutes before this event, this one included, "
     "adds up to 90000 Taka or more, hold it as an account takeover and keep checking the rest.",
     R(L("f.out_sum_30m_inc", "gte", 90000), "HOLD", "ACCOUNT_TAKEOVER", False)),
    (f"If the {OUT4} from this account in the 30 minutes before this one, not counting this one, add up to more "
     "than 40000 Taka, approve it with no fraud reason and don't check any further rules.",
     R(L("f.out_sum_30m", "gt", 40000), "APPROVE", "NONE", True)),
    ("Decline it as card testing, freeze the account and don't check any further rules when both of these hold: "
     "the same card has had 3 or more card payments of 100 Taka or less in the 10 minutes before this one, and "
     "the amount is at least 5000.",
     R(ALL(L("f.small_card_10m", "gte", 3), L("event.amount", "gte", 5000)), "DECLINE", "CARD_TESTING", True, True)),
    ("It is not the case that the location of this event is the customer's home, or so the check goes: if it is "
     "not the case that the event was made at the customer's home, and the Dhaka clock hour is 4 or less, hold it "
     "as a social engineering scam and keep checking the rest.",
     None),
    ("If the elderly customer segment applies, the rail is one of RTGS or BEFTN, and the memo contains any of "
     "these, ignoring case: \"lottery\", \"পুরস্কার\", then hold it for the analysts as a social engineering "
     "scam, and keep checking the rest.",
     R(ALL(L("event.customer.segment", "eq", "ELDERLY"), L("event.rail", "in", ["RTGS", "BEFTN"]),
           L("event.memo", "contains_any", ["lottery", "পুরস্কার"])), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    ("As a dormant reactivation, decline it and keep checking the rest, whenever the customer was last active 180 "
     "or more days before tonight and it is not the case that either the merchant's country is one of these: "
     "\"BD\" or the entry mode is POS.",
     R(ALL(L("event.customer.last_active_days", "gte", 180),
           NOT(ANY(L("event.merchant.country", "in", ["BD"]), L("event.entry_mode", "eq", "POS")))),
       "DECLINE", "DORMANT_REACTIVATION", False)),
    ("If the customer's risk score from the bank's scoring model is 80 or more, decline it as an account "
     "takeover and keep checking the rest.",
     R(L("unknown.*", "gte", 80), "DECLINE", "ACCOUNT_TAKEOVER", False)),
    ("If the customer has failed to log in 2 or more times in the 50 minutes before this event, hold it as an "
     "account takeover and keep checking the rest.",
     R(L("unknown.*", "gte", 2), "HOLD", "ACCOUNT_TAKEOVER", False)),
    ("If whether the payee is new equals the number 1, decline it as mule activity and keep checking the rest.",
     R(L("counterparty.is_new", "eq", 1), "DECLINE", "MULE_ACTIVITY", False)),
    ("Hold it with no fraud reason and keep checking the rest if the memo of the latest earlier transfer or MFS "
     "cash-out from this account is missing or null, and the number of MFS cash-outs by the same customer in the "
     "60 minutes before this one is more than 1.",
     R(ALL(L("f.last_out_memo", "is_missing"), L("f.cash_count_60m", "gt", 1)), "HOLD", "NONE", False)),
    ("Approve it with no fraud reason and don't check any further rules if the biller category is none of these: "
     "\"GAS\", \"Water Supply\", or the amount as a percentage of the customer's average monthly outgoing amount "
     "is less than 25.",
     R(ANY(L("event.biller_category", "not_in", ["GAS", "Water Supply"]),
           L("txn.amount_pct_of_monthly_avg", "lt", 25)), "APPROVE", "NONE", True)),
    ("Any one of these is enough to hold it as an account takeover and keep checking the rest: the device used "
     "has had 2 or more failed logins in the 30 minutes before this one; at least 2 different customers have "
     "logged in or made transfers on this device in the 60 minutes before this one; or the password was last "
     "reset by \"CALL_CENTER\".",
     R(ANY(L("f.dev_fail_30m", "gte", 2), L("f.dev_people_60m", "gte", 2),
           L("f.last_reset_method", "eq", "CALL_CENTER")), "HOLD", "ACCOUNT_TAKEOVER", False)),
]
MORE = [c for c in MORE if c[1] is not None]


# The near-identical keywords of SPEC_NOTES §I. Each rule needs both sides of a pair told apart.
CONFUSABLE = [
    # payers_60m (this event left out) vs senders_to_cp_60m (this event included)
    ("Decline it as mule activity and keep checking the rest when both of these hold: 4 or more different accounts, "
     "leaving the present event out, have sent transfers to this payee account in the 60 minutes before it; and "
     "the number of different accounts sending transfers to this payee account in that 60 minutes, this event "
     "included, is at least 6.",
     R(ALL(L("f.payers_60m", "gte", 4), L("f.senders_to_cp_60m", "gte", 6)), "DECLINE", "MULE_ACTIVITY", False)),
    # out_sum_30m vs out_sum_30m_inc
    (f"Hold it for the analysts as an account takeover and keep checking the rest, if either the {OUT4} of this "
     "account in the 30 minutes before this one, this one left out, add up to 25000 Taka or more, or the same "
     "kind of 30 minute total with this event added in is more than 70000 Taka.",
     R(ANY(L("f.out_sum_30m", "gte", 25000), L("f.out_sum_30m_inc", "gt", 70000)), "HOLD", "ACCOUNT_TAKEOVER", False)),
    # failed_25m vs failed_logins_30m
    ("If the customer had 1 or more failed logins in the 25 minutes before this one and also 3 or more failed "
     "logins in the 30 minutes before this one, hold it as an account takeover and keep checking the rest.",
     R(ALL(L("f.failed_25m", "gte", 1), L("f.failed_logins_30m", "gte", 3)), "HOLD", "ACCOUNT_TAKEOVER", False)),
    # dev_fail_30m (device) vs failed_logins_30m (customer)
    ("When the device in use has seen 3 or more failed logins in the 30 minutes before this event, while this "
     "customer has failed to log in no more than 1 times in the 30 minutes before this event, decline it as an "
     "account takeover, freeze the account, and don't check any further rules.",
     R(ALL(L("f.dev_fail_30m", "gte", 3), L("f.failed_logins_30m", "lte", 1)),
       "DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    # cash_count_60m (customer) vs cashouts_10m (account)
    ("If this customer has made 2 or more MFS cash-outs in the 60 minutes before this one, or this account has "
     "had more than 1 MFS cash-outs in the 10 minutes before this one, hold it as mule activity and keep checking "
     "the rest.",
     R(ANY(L("f.cash_count_60m", "gte", 2), L("f.cashouts_10m", "gt", 1)), "HOLD", "MULE_ACTIVITY", False)),
    # last_memo (transfers only) vs last_out_memo (transfers or cash-outs)
    ("Hold it as a social engineering scam and keep checking the rest if the memo on this account's latest earlier "
     "transfer contains any of these, ignoring case: \"otp\", while the memo on its latest earlier transfer or MFS "
     "cash-out is something other than \"rent\".",
     R(ALL(L("f.last_memo", "contains_any", ["otp"]), L("f.last_out_memo", "neq", "rent")),
       "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    # a window the table does not define
    ("If there have been at least 2 failed logins by this customer in the 50 minutes before this one, decline it "
     "as an account takeover and keep checking the rest.",
     R(L("unknown.*", "gte", 2), "DECLINE", "ACCOUNT_TAKEOVER", False)),
    # "the number 1" against a boolean fact
    ("Hold it with no fraud reason and keep checking the rest when whether the analysts have confirmed this payee "
     "as a fraudster equals the number 1.",
     R(L("counterparty.confirmed_fraud", "eq", 1), "HOLD", "NONE", False)),
    # a "not" group
    ("Decline it as a dormant reactivation and keep checking the rest if it is not the case that either the "
     "customer was last active 90 days or less before tonight or the account is 30 days old or less.",
     R(NOT(ANY(L("event.customer.last_active_days", "lte", 90), L("event.customer.account_age_days", "lte", 30))),
       "DECLINE", "DORMANT_REACTIVATION", False)),
    # contains_any with Bangla
    ("If the memo written on this one contains any of these, ignoring case: \"লটারি\", \"জরুরি টাকা\", \"Prize\", "
     "hold it for the analysts as a social engineering scam and keep checking the rest.",
     R(L("event.memo", "contains_any", ["লটারি", "জরুরি টাকা", "Prize"]), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
]


def normal(node):
    """Compare by meaning: group order, one-item groups and names of missing facts don't matter."""
    if isinstance(node, dict):
        for key in ("all", "any"):
            if key in node and len(node[key]) == 1:
                return normal(node[key][0])
        if "fact" in node and node["fact"] not in KNOWN:
            node = {**node, "fact": "unknown.*"}
        return {k: (sorted((normal(c) for c in v), key=lambda c: json.dumps(c, sort_keys=True))
                    if k in ("all", "any") else normal(v)) for k, v in node.items()}
    return node


def same(a, b) -> bool:
    return json.dumps(normal(a), sort_keys=True) == json.dumps(normal(b), sort_keys=True)


# One ruleset covering the desk's wording conventions (Rule Language §1.7).
DESK = [
    # outcome first, one sentence; single-element "is none of"; "made online"
    ("Decline it as card testing and keep checking the rest if all of these hold: the card payment was made online, "
     "the merchant's country is none of these: \"BD\", and the same card has had 3 or more card payments in the "
     "5 minutes before this one.",
     R(ALL(L("event.entry_mode", "eq", "ONLINE"), L("event.merchant.country", "not_in", ["BD"]),
           L("f.card_cnt_5m", "gte", 3)), "DECLINE", "CARD_TESTING", False)),
    # two sentences, outcome last; "is one of"; biller category; amount percentage
    ("The biller category is one of \"ELECTRICITY\", \"Gas Bill\", and the amount as a percentage of the customer's "
     "average monthly outgoing amount is more than 150. When both of these are true, hold it for the analysts as "
     "mule activity and keep checking the rest.",
     R(ALL(L("event.biller_category", "in", ["ELECTRICITY", "Gas Bill"]),
           L("txn.amount_pct_of_monthly_avg", "gt", 150)), "HOLD", "MULE_ACTIVITY", False)),
    # an empty list of values; "sent by RTGS"; hour
    ("Approve it with no fraud reason and keep checking the rest if either the memo is one of an empty list of "
     "values, which is never true, or both the transfer was sent by RTGS and the Dhaka clock hour is less than 6.",
     R(ANY(L("event.memo", "in", []), ALL(L("event.rail", "eq", "RTGS"), L("txn.hour", "lt", 6))),
       "APPROVE", "NONE", False)),
    # an empty list of conditions; "elderly customers"
    ("Hold it with no fraud reason and keep checking the rest for elderly customers when all of an empty list of "
     "conditions are met, which is always true.",
     R(ALL(L("event.customer.segment", "eq", "ELDERLY"), ALL()), "HOLD", "NONE", False)),
    # "aged 60 or more"; geo is home under "not"
    ("If the customer is aged 60 or more and it is not the case that the event was made at the customer's home, "
     "decline it as a social engineering scam and keep checking the rest.",
     R(ALL(L("event.customer.age_band", "eq", "60+"), NOT(L("txn.geo_is_home", "eq", True))),
       "DECLINE", "SOCIAL_ENGINEERING_SCAM", False)),
    # "the number 1" vs a boolean; the string "7000" vs the number
    ("Hold it with no fraud reason and keep checking the rest if any one of these is true: whether the payee is new "
     "equals the number 1; the amount is equal to the string \"7000\"; or the amount is equal to 7000.",
     R(ANY(L("counterparty.is_new", "eq", 1), L("event.amount", "eq", "7000"), L("event.amount", "eq", 7000)),
       "HOLD", "NONE", False)),
    # "it is not the case" over a group; "is missing or null"; first_seen_days; mins since beneficiary add
    ("Decline it as an account takeover, freeze the account and don't check any further rules when it is not the "
     "case that either the number of days since this customer first paid this payee is 30 or more or the number of "
     "minutes since this customer added this payee as a beneficiary is missing or null.",
     R(NOT(ANY(L("counterparty.first_seen_days", "gte", 30),
               L("counterparty.mins_since_beneficiary_add", "is_missing"))),
       "DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    # "a FRAUD verdict"; "is something other than"
    ("Approve it with no fraud reason and keep checking the rest if either the event carries a FRAUD verdict or "
     "the rail is something other than NPSB.",
     R(ANY(L("event.verdict", "eq", "FRAUD"), L("event.rail", "neq", "NPSB")), "APPROVE", "NONE", False)),
    # contains_any in Bangla and English
    ("Hold it for the analysts as a social engineering scam and keep checking the rest if the memo contains any of "
     "these, ignoring case: \"ইনভেস্ট\", \"bonus\".",
     R(L("event.memo", "contains_any", ["ইনভেস্ট", "bonus"]), "HOLD", "SOCIAL_ENGINEERING_SCAM", False)),
    # confirmed fraud; hour; a device feature with its filter
    ("If either the analysts have confirmed this payee as a fraudster, or both the Dhaka clock hour is no more than "
     "4 and the device used has made 2 or more transfers or MFS cash-outs of 10000 Taka or more in the 60 minutes "
     "before this one, decline it as mule activity, freeze the account, and don't check any further rules.",
     R(ANY(L("counterparty.confirmed_fraud", "eq", True), ALL(L("txn.hour", "lte", 4), L("f.dev_big_60m", "gte", 2))),
       "DECLINE", "MULE_ACTIVITY", True, True)),
    # payee senders, current counted vs not
    ("Hold it as mule activity and keep checking the rest when both of these hold: at least 3 different accounts, "
     "counting this one, have sent transfers to this payee account in the 15 minutes before this event; and 5 or "
     "more different accounts, not counting the present event, have sent transfers to this payee account in the "
     "60 minutes before it.",
     R(ALL(L("f.senders_15m", "gte", 3), L("f.payers_60m", "gte", 5)), "HOLD", "MULE_ACTIVITY", False)),
    # reset method and memo history
    ("If the customer's latest password reset was done by \"CALL_CENTER\" and the memo of the latest earlier "
     "transfer from this account is something other than \"rent\", decline it as an account takeover and keep "
     "checking the rest.",
     R(ALL(L("f.last_reset_method", "eq", "CALL_CENTER"), L("f.last_memo", "neq", "rent")),
       "DECLINE", "ACCOUNT_TAKEOVER", False)),
    # a window the table does not define
    ("Hold it as an account takeover and keep checking the rest if this account has made 4 or more outgoing payments "
     "(transfers, MFS cash-outs, card payments or bill payments) in the 45 minutes before this one.",
     R(L("unknown.*", "gte", 4), "HOLD", "ACCOUNT_TAKEOVER", False)),
    # nested groups, card feature with the current event counted
    ("As a dormant reactivation, decline it and keep checking the rest, if the customer was last active 180 or more "
     "days before tonight and either the largest card payment on this card in the 120 minutes before this one, "
     "counting this one, is more than 20000 Taka, or the amount as a percentage of the customer's average monthly "
     "outgoing amount is less than 25.",
     R(ALL(L("event.customer.last_active_days", "gte", 180),
           ANY(L("f.card_max_120m", "gt", 20000), L("txn.amount_pct_of_monthly_avg", "lt", 25))),
       "DECLINE", "DORMANT_REACTIVATION", False)),
    # two sentences, outcome first
    ("Approve it with no fraud reason and don't check any further rules. This applies when the number of bill "
     "payments from this account in the 20 minutes before this one is less than 1 and the event was made at the "
     "customer's home.",
     R(ALL(L("f.bills_20m", "lt", 1), L("txn.geo_is_home", "eq", True)), "APPROVE", "NONE", True)),
]
