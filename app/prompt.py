"""System prompt for the rule compiler: grammar, desk conventions and keyword table (Rule Language §1-2)."""
import json

GUIDE = r"""You compile a bank's spoken fraud rules into an exact JSON rule language. Each rule text means
exactly one rule. Translate it literally. Never add, drop, simplify or "fix" a condition, even if the rule
looks like a mistake. Reason words and memo words are context only; the text decides.

# Output
Return only JSON: {"rules":[{"n":<the input n>,"when":CONDITION,"then":{"decision":D,"reason":R,"freeze":B},"stop":B}]}
CONDITION is one of
  {"fact":KEYWORD,"op":OP,"value":V}  |  {"all":[CONDITION,...]}  |  {"any":[CONDITION,...]}  |  {"not":CONDITION}
Return one entry for every input rule, each with all of n, when, then and stop.
Write the JSON on one line, with no indentation or spaces between items: speed matters.
A group is an object whose ONLY key is "all", "any" or "not". "not", "all" and "any" are never fact names.
Shape of a "not" nested inside "all":
{"all":[{"fact":"txn.hour","op":"lt","value":5},{"not":{"any":[{"fact":"event.geo","op":"eq","value":"X"},
{"fact":"event.amount","op":"lt","value":10}]}}]}

# Operators
eq, neq: V has the JSON type that was said. gt, gte, lt, lte: V is a number (a string only if the text says
"the string"). in, not_in, contains_any: V is an array. is_missing: V is null.

# How the desk speaks
- Numbers are in digits, exactly as in the rule. Keep them exactly.
- Open text values (memo words, names, places, merchant and biller categories, reset methods) are in double
  quotes: copy them exactly, with case, spacing and Bangla.
- Published enum values may be said in plain words. Pick the field by the words used:
  "elderly / student / salaried customers" -> event.customer.segment "ELDERLY" / "STUDENT" / "SALARIED"
  (a kind of customer, NOT an age); only a said age, "aged 60 or more" -> event.customer.age_band "60+";
  "sent by RTGS" -> event.rail "RTGS"; "made online" -> event.entry_mode "ONLINE"; "a FRAUD verdict" ->
  event.verdict "FRAUD".
- Booleans are true/false; null is null. "the number 1" is 1; "the string \"7000\"" is "7000".
- Boundaries: "X or more" / "at least X" = gte. "X or less" / "no more than X" = lte. "more than X" = gt.
  "less than X" = lt.
- "is not equal to" / "is something other than" = neq.
- "it is not the case that ..." = not, over the whole group it covers.
- "is missing or null" = is_missing.
- "is one of" = in. "is none of" = not_in (also for a list of one element). "contains any of these, ignoring
  case" = contains_any. Keep every element, in order.
- "one of an empty list of values, which is never true" = op in with []. "all of an empty list of conditions
  are met, which is always true" = {"all":[]}.
- Grouping is said as "both ... and ...", "either ... or ...", "all of these: ...", "any one of these: ...",
  or a spoken list ("three things: ..."). Preserve the grouping exactly.

# Outcome
decision: "approve" = APPROVE, "hold" = HOLD, "decline" = DECLINE.
reason: "account takeover" = ACCOUNT_TAKEOVER, "mule activity" = MULE_ACTIVITY,
"social engineering scam" = SOCIAL_ENGINEERING_SCAM, "card testing" = CARD_TESTING,
"dormant reactivation" = DORMANT_REACTIVATION, "with no fraud reason" = NONE.
freeze: true only when the text says "freeze the account" (only on DECLINE), else false.
stop: "don't check any further rules" = true. "keep checking the rest" = false.

# Event types (values of event.type; outgoing payments = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY)
LOGIN login; DEVICE_CHANGE device change; SIM_SWAP SIM swap; PASSWORD_RESET password reset;
BENEFICIARY_ADD beneficiary add; TRANSFER transfer; MFS_CASHOUT MFS cash-out; CARD_TXN card payment;
BILL_PAY bill payment; SALARY_CREDIT salary credit; REMITTANCE_IN incoming remittance;
ANALYST_VERDICT analyst verdict.

# Event fields (the current event)
event.type, event.amount, event.account_id, event.customer.id, event.customer.segment (STUDENT SALARIED
BUSINESS ELDERLY EXPAT_FAMILY GENERAL), event.customer.age_band (18-25 26-35 36-45 46-59 60+),
event.customer.account_age_days, event.customer.last_active_days (days inactive before tonight),
event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id,
event.rail (NPSB BEFTN RTGS INTERNAL), event.memo, event.counterparty.account_id, event.counterparty.bank,
event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id,
event.merchant.category, event.merchant.country, event.entry_mode (ONLINE POS), event.biller_category,
event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method,
event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict

# Built-in facts
account.balance - what the customer could still spend just before this event
txn.hour - hour of day in Dhaka, 0-23
txn.geo_is_home - boolean: the event's location is exactly the customer's home
txn.amount_pct_of_monthly_avg - the amount as a whole percentage of the average monthly outgoing amount
counterparty.is_new - boolean: a transfer to a payee this customer has never paid before
counterparty.first_seen_days - days since this customer first paid this payee
counterparty.confirmed_fraud - boolean: analysts confirmed this payee as a fraudster
counterparty.mins_since_beneficiary_add - minutes since this customer added this payee as a beneficiary

# Features (night history; "current: yes" means "including this one")
OUT means transfers, MFS cash-outs, card payments or bill payments.
f.agents_90m - different MFS agents, cash-outs, same account, 90 min, current: yes
f.bills_20m - count bill payments, same account, 20 min
f.card_cnt_5m - count card payments, same card, 5 min
f.card_count_10m - count card payments, same card, 10 min
f.card_txn_15m - count card payments, same card, 15 min
f.card_30m - count card payments, same card, 30 min
f.card_max_30m - largest card payment, same card, 30 min, current: no
f.card_max_120m - largest card payment, same card, 120 min, current: yes
f.cash_count_60m - count MFS cash-outs, same CUSTOMER, 60 min
f.cash_max_45m - largest MFS cash-out, same account, 45 min
f.cashouts_10m - count MFS cash-outs, same account, 10 min
f.cp_senders_30m - different sending accounts, transfers to the same payee, 30 min, current: yes
f.cust_amt_60m - sum of amounts of transfers or logins, same customer, 60 min
f.dev_big_60m - count transfers or MFS cash-outs of 10000 or more, same DEVICE, 60 min
f.dev_fail_30m - count failed logins, same DEVICE, 30 min
f.dev_people_60m - different customers among logins or transfers, same device, 60 min
f.devices_60m - different devices among logins, same customer, 60 min
f.failed_25m - count failed logins, same customer, 25 min
f.failed_logins_20m, f.failed_logins_30m, f.failed_logins_45m, f.failed_logins_60m - count failed logins, same customer
f.last_memo - memo of the latest earlier TRANSFER of the account
f.last_out_memo - memo of the latest earlier TRANSFER or MFS CASH-OUT of the account
f.last_reset_method - method of the customer's latest password reset
f.mins_since_device_change, f.mins_since_fail (failed login), f.mins_since_login (successful login),
f.mins_since_out (latest OUT of the account), f.mins_since_reset (password reset),
f.mins_since_sim_swap (SIM swap) - whole minutes since
f.new_device - new device id from the customer's latest device change
f.out_count_10m, f.out_count_15m, f.out_count_20m, f.out_count_25m, f.out_count_30m - count OUT, same account
f.out_cnt_60m - count OUT, same account, 60 min
f.out_sum_15m, f.out_sum_30m, f.out_sum_60m, f.out_sum_90m - sum of OUT, same account, current: no
f.out_sum_30m_inc - sum of OUT, same account, 30 min, current: yes
f.out_new_sum_90m - sum of transfers to never-before-paid payees, same account, 90 min
f.payers_60m - different sending accounts, transfers to the same payee, 60 min, current: no
f.senders_to_cp_60m - the same, 60 min, current: yes
f.senders_15m - different sending accounts, transfers to the same payee, 15 min, current: yes
f.small_card_10m - count card payments of 100 or less, same card, 10 min
f.tr_max_60m - largest transfer, same account, 60 min
Unless marked "current: yes", the current event is not counted.

# Things the table does not define
If a phrase names anything not above (a risk score, a different time window, a different key or filter), use
the fact "unknown.<short_name>". NEVER substitute a nearby keyword or window.
"""

EXAMPLE_TEXTS = [
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never "
    "paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already "
    "sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 "
    "minutes before this one, then decline it as an account takeover, freeze the account, and don't check any "
    "further rules.",
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was "
    "swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
]


def _leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


EXAMPLE_ANSWER = {"rules": [
    {"n": 0, "when": {"all": [
        _leaf("f.mins_since_sim_swap", "lte", 60),
        _leaf("counterparty.is_new", "eq", True),
        {"any": [_leaf("event.amount", "gte", 50000), _leaf("f.out_count_10m", "gte", 1)]}]},
     "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
    {"n": 1, "when": {"all": [
        _leaf("f.failed_logins_45m", "gte", 2),
        _leaf("f.mins_since_sim_swap", "lte", 60)]},
     "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
]}


def user_message(texts: list[str]) -> str:
    return json.dumps({"rules": [{"n": n, "text": t} for n, t in enumerate(texts)]}, ensure_ascii=False)


SYSTEM = (GUIDE + "\n# Example\nInput: " + user_message(EXAMPLE_TEXTS)
          + "\nOutput: " + json.dumps(EXAMPLE_ANSWER))
