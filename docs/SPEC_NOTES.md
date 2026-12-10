# SPEC_NOTES.md — precision notes for Night Watch (read with docs/*.pdf)

These are the details most implementations will get wrong. The PDFs are the source of truth; this file only highlights.

## A. Types (Python traps)
- `bool` is a subclass of `int` in Python. `True == 1` is True in Python but MUST be false in the rule language.
  Use a strict type check: number = `type(x) is int` (never bool); bool = `type(x) is bool`.
- `amount`: must be `type is int` and > 0. `true`, `100.0`, `"100"`, `0`, `-5` -> 400 INVALID_FIELD.
- Numbers may exceed 32 bits (Python int is fine).
- Timestamps: exactly `YYYY-MM-DDTHH:MM:SS+06:00` (regex + real datetime check). Anything else -> INVALID_FIELD.
- Unknown extra fields on any event: ignore.
- Field present with value null -> MISSING_FIELD (except `memo`, which may be absent or null).

## B. Responses
- Non-money event (incl. ANALYST_VERDICT, SESSION_START, RULES_UPDATE, SESSION_END, LOGIN, ...):
  exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
- Money-in (SALARY_CREDIT, REMITTANCE_IN): APPROVE, ["NONE"], [], [], balance_after, explanation. No rules, no facts. Credited even if frozen.
- Steps 2/3 (frozen / insufficient): matched_rules [], actions [], balance_after (unchanged), explanation, no facts (or {}).
- `balance_after` = AVAILABLE balance after the event (holds already subtracted).
- `explanation` required on every money event (not scored, but must be a string).
- Errors: `{"error": "<CODE>"}` with exact status.

## C. Ordering / idempotency
- Process strictly in seq order per session. A request for seq k waits (holding the HTTP request open) until all seq < k are processed or given up.
- Gap: if the next expected seq is missing while a later seq is waiting, wait `gap_timeout_ms` (1500) from when the later one started waiting, then give it up and continue.
- A given-up seq that arrives later -> 409 STALE_SEQ (late copies arrive >= 4 s after give-up).
- Duplicate of a processed seq: compare payload ignoring `received_at`. Same -> return the EXACT stored status+body (even if rules changed since). Different -> 409 PAYLOAD_MISMATCH.
- Duplicate of a seq that is still waiting in the buffer -> wait, then return the same response.
- A 400 event is NOT stored and does NOT take its seq's turn; keep waiting for a valid copy of that seq.
- A 422 on SESSION_START / RULES_UPDATE DOES take its turn; a duplicate gets the same 422.
  - Failed SESSION_START: night exists with config + accounts, no rules -> every rule-engine event gets the ruleset default.
  - Failed RULES_UPDATE: previous ruleset stays.
- UNKNOWN_SESSION: session_id never had a SESSION_START.
- Every request must be answered in < 8 s total (waiting + compiling included).
- Run ONE process, ONE worker (state is in memory). Per-session asyncio lock.

## D. Money mechanics
- Pipeline order (§10.2): money-in -> frozen -> funds (available < amount) -> rules -> hold capacity -> freeze -> apply+store.
- APPROVE debits. HOLD reserves (lowers available). DECLINE: nothing.
- Approved INTERNAL transfer credits the receiving A- account immediately; a held one credits it only on LEGIT verdict.
- INTERNAL with counterparty.account_id not in config.accounts -> 400 UNKNOWN_ACCOUNT.
- Hold capacity: count FINAL HOLDs per Dhaka clock hour of the event's `ts` (e.g. 23:00:00–23:59:59). A HOLD downgraded at step 5 does not count. Resolving a hold never gives capacity back.
- Step 5: decision -> APPROVE, reason_codes -> ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged, money effect = debit.
- Freeze: only if final decision is DECLINE and a matched DECLINE rule has freeze true. Freeze is permanent for the night. Later money-out from that account -> DECLINE ["ACCOUNT_FROZEN"].
- ANALYST_VERDICT (always ACK): only acts if the stored decision for ref_seq was HOLD and still open.
  FRAUD -> release reservation. LEGIT -> capture (final debit) + credit receiver if INTERNAL.
  FRAUD on a TRANSFER we processed -> mark its counterparty.account_id as confirmed fraud (regardless of our decision). Repeats change nothing.

## E. Rule engine
- Only money-OUT events reaching step 4 run rules: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
- Ruleset in force = SESSION_START's or the latest RULES_UPDATE before this seq.
- Disabled rules: skipped completely; don't compile-fail on them; their facts are NOT echoed.
- Order: priority ascending, ties by id ascending (plain string compare).
- Stop rule that matches ends evaluation. Stop rule that doesn't match: no effect.
- No match -> default {decision, reason} -> reason_codes [default.reason], matched_rules [].
- Multiple matches (ASSUMPTION, not stated in docs; keep in ONE function): final decision = most severe (DECLINE > HOLD > APPROVE); reason_codes = reasons of matched rules in evaluation order.
- Leaf with missing/null/wrong-type fact -> false for EVERY op except is_missing (also neq, not_in). `not` flips it to true — intended.
- eq/neq: same JSON type required (bool vs number never equal). in/not_in: element of a different type never equals.
- gt/gte/lt/lte: fact and value must be numbers (not bool).
- contains_any: fact must be a string; NFC-normalize + lowercase both sides; substring; empty list -> false; empty-string element matches any present string.
- Empty all -> true. Empty any -> false.

## F. facts in the response
- For every response that reached the rule engine: one entry per fact/feature keyword read by ANY enabled rule of the live ruleset (even rules not evaluated because of an earlier stop), computed for THIS event; null if missing.
- Do NOT include event.* keywords. Unknown keywords: send null or omit.

## G. Built-in facts (money-out only)
- account.balance: available balance just before this event.
- txn.hour: hour of `ts` in +06:00.
- txn.geo_is_home: only events that carry `geo` (TRANSFER, MFS_CASHOUT); missing on CARD_TXN/BILL_PAY. Exact string equality with customer.home_geo.
- txn.amount_pct_of_monthly_avg: `amount * 100 // max(1, avg_monthly_out)` (integer math).
- counterparty.is_new: TRANSFER only; first_seen is null.
- counterparty.first_seen_days: TRANSFER only; (date of ts in Dhaka) − first_seen date, in calendar days. Missing if first_seen null.
- counterparty.confirmed_fraud: TRANSFER only; true/false.
- counterparty.mins_since_beneficiary_add: TRANSFER only; floor minutes since this customer's latest earlier BENEFICIARY_ADD with beneficiary.account_id == counterparty.account_id. Missing if never.

## H. Features (history = valid, non-duplicate, processed events, in seq order, ANY decision, incl. events before the RULES_UPDATE)
- Window "W minutes before": past event ts in [t − W*60s, t], both ends inclusive.
- "mins since": floor((t − t_prev) seconds / 60).
- If the CURRENT event has no value at the feature's key (e.g. card_id on a TRANSFER, device_id on a BILL_PAY) -> feature missing (null).
- Past event with no value at the key never counts.
- OUT = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.

| keyword | counts | key | window | current counts? | empty |
|---|---|---|---|---|---|
| f.agents_90m | distinct agent_id of MFS_CASHOUT | account_id | 90 | YES | 0 |
| f.bills_20m | count BILL_PAY | account_id | 20 | no | 0 |
| f.card_30m | count CARD_TXN | card_id | 30 | no | 0 |
| f.card_cnt_5m | count CARD_TXN | card_id | 5 | no | 0 |
| f.card_count_10m | count CARD_TXN | card_id | 10 | no | 0 |
| f.card_max_120m | max amount CARD_TXN | card_id | 120 | YES | missing |
| f.card_max_30m | max amount CARD_TXN | card_id | 30 | no | missing |
| f.card_txn_15m | count CARD_TXN | card_id | 15 | no | 0 |
| f.cash_count_60m | count MFS_CASHOUT | customer.id | 60 | no | 0 |
| f.cash_max_45m | max amount MFS_CASHOUT | account_id | 45 | no | missing |
| f.cashouts_10m | count MFS_CASHOUT | account_id | 10 | no | 0 |
| f.cp_senders_30m | distinct account_id of TRANSFER | counterparty.account_id | 30 | YES | 0 |
| f.cust_amt_60m | sum amount of TRANSFER, LOGIN (logins skipped: no amount) | customer.id | 60 | no | 0 |
| f.dev_big_60m | count TRANSFER/MFS_CASHOUT with amount >= 10000 | device_id | 60 | no | 0 |
| f.dev_fail_30m | count LOGIN success==false | device_id | 30 | no | 0 |
| f.dev_people_60m | distinct customer.id of LOGIN/TRANSFER | device_id | 60 | no | 0 |
| f.devices_60m | distinct device_id of LOGIN | customer.id | 60 | no | 0 |
| f.failed_25m | count LOGIN success==false | customer.id | 25 | no | 0 |
| f.failed_logins_{20,30,45,60}m | count LOGIN success==false | customer.id | N | no | 0 |
| f.last_memo | memo of latest earlier TRANSFER | account_id | all night | no | missing (also if that memo absent/null) |
| f.last_out_memo | memo of latest earlier TRANSFER/MFS_CASHOUT | account_id | all night | no | missing (same) |
| f.last_reset_method | method of latest earlier PASSWORD_RESET | customer.id | all night | no | missing |
| f.mins_since_device_change | latest DEVICE_CHANGE | customer.id | all night | no | missing |
| f.mins_since_fail | latest LOGIN success==false | customer.id | all night | no | missing |
| f.mins_since_login | latest LOGIN success==true | customer.id | all night | no | missing |
| f.mins_since_out | latest OUT | account_id | all night | no | missing |
| f.mins_since_reset | latest PASSWORD_RESET | customer.id | all night | no | missing |
| f.mins_since_sim_swap | latest SIM_SWAP | customer.id | all night | no | missing |
| f.new_device | new_device_id of latest DEVICE_CHANGE | customer.id | all night | no | missing |
| f.out_cnt_60m | count OUT | account_id | 60 | no | 0 |
| f.out_count_{10,15,20,25,30}m | count OUT | account_id | N | no | 0 |
| f.out_new_sum_90m | sum amount of TRANSFER with first_seen missing/null | account_id | 90 | no | 0 |
| f.out_sum_30m_inc | sum amount OUT | account_id | 30 | YES | 0 |
| f.out_sum_{15,30,60,90}m | sum amount OUT | account_id | N | no | 0 |
| f.payers_60m | distinct account_id of TRANSFER | counterparty.account_id | 60 | no | 0 |
| f.senders_15m | distinct account_id of TRANSFER | counterparty.account_id | 15 | YES | 0 |
| f.senders_to_cp_60m | distinct account_id of TRANSFER | counterparty.account_id | 60 | YES | 0 |
| f.small_card_10m | count CARD_TXN with amount <= 100 | card_id | 10 | no | 0 |
| f.tr_max_60m | max amount TRANSFER | account_id | 60 | no | missing |

"Current counts" only if the current event itself qualifies (right type, same key, passes the filter).
Any window not listed (e.g. failed logins in 50 minutes, out_count_60m) is NOT defined -> missing.

## I. LLM compiler — disambiguation hints (put these in the prompt)
Near-identical keywords are told apart by: event type(s), key (account vs customer vs card vs device vs payee), window, filter, and whether the current event counts.
- out_count_{N}m (N=10,15,20,25,30) vs out_cnt_60m (60 only).
- out_sum_30m (current excluded) vs out_sum_30m_inc ("including this one").
- payers_60m (current excluded) vs senders_to_cp_60m (current included); senders_15m and cp_senders_30m include current.
- failed_25m vs failed_logins_{20,30,45,60}m (by window); dev_fail_30m is per DEVICE, not customer.
- cash_count_60m is per CUSTOMER; cashouts_10m / cash_max_45m / agents_90m per ACCOUNT.
- card_30m / card_cnt_5m / card_count_10m / card_txn_15m: all per card, by window.
- last_memo = transfers only; last_out_memo = transfers or MFS cash-outs.
- "SIM swapped N minutes ago or less" -> f.mins_since_sim_swap lte N.
- "a payee they have never paid before" -> counterparty.is_new eq true.
- Boundaries: "X or more"/"at least X" gte; "more than X" gt; "X or less"/"no more than X" lte; "less than X" lt.
- "the number 1" / "the string \"7000\"" -> keep that exact JSON type in value.
- Quoted values are exact (case, spaces, Bangla).
- Plain-word enums: "elderly customers" -> "ELDERLY", "aged 60 or more" -> "60+", "sent by RTGS" -> "RTGS".
- "it is not the case that ..." -> not over that whole group. "is missing or null" -> is_missing.
- Outcome words: approve/hold/decline; "as an account takeover" etc.; "with no fraud reason" -> NONE; "freeze the account" -> freeze true; "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Anything the table doesn't define -> emit a keyword that isn't in the table (reads missing). Never approximate to a nearby window.
- Post-validate: every keyword is in the table OR deliberately unknown; ops valid; freeze only with DECLINE.
- Compile only enabled rules. One call per ruleset, temperature 0, cache by text. Optional: 2 parallel calls, accept if identical, else 3rd call majority.
