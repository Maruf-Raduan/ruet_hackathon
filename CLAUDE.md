# Night Watch: RUET CSE Fest 2K27 AI Hackathon, Mission 01 (online prelim)

DEADLINE: submissions lock 10 Dec 2026, 10:00 PM Bangladesh time (UTC+06:00). No commits or redeploys after that.
A working, deployed, mostly-correct service beats a perfect one that is not deployed. Deploy early (by ~8:00 PM), then improve.

## Source of truth
- docs/problem_statement.txt and docs/rule_language.txt: full text of the two PDFs. READ THEM. Every rule is stated once.
- docs/Night_Watch_Night_0.json: one practice night with the exact expected status and body for every delivery.
- This file is a condensed map. If it disagrees with docs/, docs/ wins.

## What we build
One HTTP service, deployed at a public HTTPS URL (Render / Railway / Fly / any):
- GET /health -> 200 {"status":"ok"}
- POST /decide -> one event in, one response out, synchronously, within 8 s.
Submit: base URL + GitHub repo + explanation video (tie-break only).

## Stack decision (keep it simple)
- Python 3.12, FastAPI + uvicorn, ONE process, ONE worker (all state lives in memory, so never run >1 worker).
- asyncio: one asyncio.Lock + ordering buffer per session_id. Sessions are fully isolated and run concurrently.
- Venv for this project: F:\hackathon\my-agent\.venv already exists (Python 3.12). Create a new one here if needed: `py -3.12 -m venv .venv`.

## Scoring (100 marks): Facts&features 18, Rule engine 14, Concurrency 12, Out-of-order 12, Consequences(Taka) 12, Ledger 10, Idempotency 9, Validation 7, Isolation 6.
Rule translation is graded only by its effect. Exactness everywhere matters more than cleverness.

## Request -> response, the pipeline
Response body (200): {decision, reason_codes, matched_rules, actions, balance_after?, facts?, explanation?}
Non-money events (and SESSION_START / RULES_UPDATE / SESSION_END / ANALYST_VERDICT / LOGIN / SIM_SWAP / DEVICE_CHANGE / PASSWORD_RESET / BENEFICIARY_ADD):
  {"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
Money IN: SALARY_CREDIT, REMITTANCE_IN. Money OUT: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
Pipeline for every valid, new money event (first step that answers ends it, except 5-7 always follow 4):
 1. Money in: credit (even if frozen), APPROVE ["NONE"], no rules, balance_after.
 2. Account frozen -> DECLINE ["ACCOUNT_FROZEN"], matched_rules [], actions [].
 3. available balance < amount -> DECLINE ["INSUFFICIENT_FUNDS"], matched [], actions [].
 4. Rule engine (below). Compute facts.
 5. Decision HOLD and this hour's hold capacity used up -> decision APPROVE, reason_codes ["HOLD_CAPACITY_EXCEEDED"], matched_rules unchanged.
    Hour = Dhaka clock hour of the event's ts. Only final HOLDs consume capacity. Capacity never returns within the hour.
 6. Final DECLINE and any matched DECLINE rule has freeze:true -> actions [{"type":"FREEZE","account_id":acc}], account frozen for rest of night.
 7. Apply money: APPROVE debits; HOLD reserves (lowers available); DECLINE nothing. INTERNAL approved transfer credits the receiving A- account immediately; held INTERNAL credits only on LEGIT verdict. Set balance_after = available balance of account_id after this event. Store response under seq.
explanation: string required on every money event (not scored).

## Rule engine
- Ruleset in force = from SESSION_START config.rules or the latest RULES_UPDATE before the event.
- Evaluate enabled rules by priority ascending, ties by id in ascending code-point order.
- Each matching rule: append id to matched_rules (evaluation order). If stop:true and matched -> stop.
- OPEN QUESTION: the two PDFs do not spell out how several matched non-stop rules combine into ONE decision. reason_codes is 'from the matched rules ... order matters' (so likely one code per matched rule, in evaluation order). For the decision, first check the Participant Guidelines PDF (ask the user for it). If still unstated, use the most severe decision among matched rules (DECLINE > HOLD > APPROVE) and keep this in ONE function so it is easy to change. Freeze: any matched DECLINE rule with freeze:true (pipeline step 6).
- No rule matched -> ruleset default {decision, reason}; reason_codes [reason].
- facts: for every enabled rule of the live ruleset, every built-in fact and feature (f.*, account.*, txn.*, counterparty.*) it reads, computed for THIS event, null if missing. Do NOT include event.* fields, disabled rules' facts, or unread features. Include them even if evaluation stopped early.
- Operators: eq neq gt gte lt lte in not_in contains_any is_missing. Strict types (bool is not a number). Missing/null/wrong type -> leaf false (also neq / not_in); `not` flips it. contains_any: NFC + lowercase both sides, substring; empty list false; "" element matches any present string. Empty all = true, empty any = false. Big ints allowed.
- Anything not in the keyword table = missing (a rule may mention undefined things on purpose; never compute them).

## Features (rule_language.txt §1.6 + keyword table §2): the biggest mark block
- History = every valid, non-duplicate event already processed this night (ANY type, any decision), in seq order. Lost / invalid / duplicate events are not in history.
- Window "in the W minutes before" = ts in [t-W, t] inclusive. "Minutes since" = floor whole minutes.
- Key must match the current event (same account / customer / card / device / payee). Current event lacks the key -> feature missing. Past event lacking the key never counts.
- Read each feature's row carefully: which event types count, whether the current event also counts, value when nothing counts (0 vs missing).
- A feature first read by a new RULES_UPDATE still sees the whole night's history -> store full history from seq 1, compute features on demand.
- Features only computed for events that reach step 4.
- Built-ins: account.balance (available before event), txn.hour (Dhaka), txn.geo_is_home, txn.amount_pct_of_monthly_avg = floor(amount*100/max(1,avg_monthly_out)), counterparty.is_new, counterparty.first_seen_days (Dhaka calendar days), counterparty.confirmed_fraud (bool, TRANSFER only), counterparty.mins_since_beneficiary_add.

## Translating spoken rules (the hard, AI part)
- Each rule's text is English; id/priority/enabled/version/default are JSON. Conventions in rule_language.txt §1.7 are STRICT: boundary words map 1:1 to operators, outcome words are fixed ("approve it / hold it / decline it", "as an account takeover"..., "and freeze the account", "and don't check any further rules" = stop true, "and keep checking the rest" = stop false), quoted strings are exact, numbers are digits, "it is not the case that" = not, "is missing or null" = is_missing, "the number 1" / "the string \"7000\"" = typed values.
- Compile ruleset at SESSION_START / RULES_UPDATE -> ACK. If it truly cannot compile -> 422 {"error":"COMPILATION_FAILED"} (takes its seq's turn; duplicates get the same 422; failed SESSION_START = no rules, default applies; failed RULES_UPDATE = keep previous ruleset). Compile time counts toward the 8 s limit.
- Approach: LLM translation to the JSON condition language (temperature 0, strict JSON, keyword table in the prompt) + a validator that checks every fact is a table keyword (else mark missing on purpose) + cache by rule text hash + compile rules of a ruleset in parallel. Have a deterministic regex parser for the fixed parts (outcome/stop/freeze/numbers/quoted strings) as a cross-check.
- LLM provider: ASK THE USER which key they have (Gemini free key, Groq, Anthropic API via Team-plan Console credits, ...). Read key from env var. Never commit keys.

## Ordering, duplicates, errors
- seq 1 = SESSION_START (sent alone, wait for ACK), seq N = SESSION_END. ts strictly increases with seq. received_at is ignored entirely.
- Process events strictly in seq order per session. If seq > next expected: hold the request (await) until the gap is filled. If a missing seq doesn't arrive within config.gap_timeout_ms (1500), give it up and move on. Must answer every request < 8 s.
- A late copy of a given-up seq -> 409 {"error":"STALE_SEQ"}.
- Duplicate (same seq, same payload) -> exactly the stored first response (status + body), even if rules changed since. Same seq, different payload -> 409 PAYLOAD_MISMATCH. (Docs: a duplicate has 'same seq, same payload'. Compare the whole JSON body canonically; if unsure about received_at, compare everything except received_at, since no rule or step uses it.)
- 400 errors: MALFORMED_JSON, MISSING_FIELD (absent or null; memo is optional), INVALID_FIELD (non-int / non-positive amount, unknown rail, bad timestamp format YYYY-MM-DDTHH:MM:SS+06:00, bad enum ...), UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT (money event account_id, or INTERNAL counterparty.account_id, not in config.accounts). Invalid event changes no state, is not stored, does not take its seq's turn.
- Analyst verdict (ref_seq): if stored decision was HOLD and still open: FRAUD releases reservation, LEGIT captures (and credits INTERNAL receiver). Otherwise no money effect. FRAUD on a TRANSFER marks its counterparty.account_id as confirmed fraud for the rest of the night (regardless of our decision).

## Testing (no grader during contest; testing is our job)
- tests/replay_night0.py: replay docs/Night_Watch_Night_0.json against the running service, honoring waves (ooo = send concurrently in that order), and diff status + body field by field (explanation not compared).
- Add our own synthetic nights for: duplicates, payload mismatch, gap timeout + stale seq, 30 concurrent money-out requests on one account (no overdraft), hold capacity, freeze, verdicts, every feature window boundary, rule-phrasing variants.

## Agents (in .claude/agents/)
- spec-checker: read-only; answers "what exactly does the spec say about X" with quotes, reviews code against the spec.
- rule-compiler: builds and tests the English -> JSON rule translator.
- feature-engine: implements facts/features exactly per the keyword table, with unit tests per row.
- test-runner: writes and runs replay/stress tests, reports diffs.
- deployer: Dockerfile / start command, deploys, checks /health and Night 0 against the public URL.
Delegate in parallel where independent. Main thread owns the architecture and integration.

## Working rules
- Update PROGRESS.md after every milestone (what works, what's next, public URL). If the session or account changes, read PROGRESS.md first.
- Commit to git often with clear messages.
- Never add fraud logic of our own. Enforce the text exactly.
