# PROGRESS (update after every milestone; read first when a new session starts)

Deadline: 10 Dec 2026, 10:00 PM BST.

## Status
- [x] Project skeleton (FastAPI, /health, /decide, per-session state) — app/main.py, app/engine.py
- [x] Validation + error codes — app/validation.py
- [x] Ordering buffer, duplicates, gap timeout, STALE_SEQ — engine.Session.submit/_drain/_gap_timer
- [x] Ledger + pipeline steps 1-7, verdicts, freeze, hold capacity
- [x] Facts & features — app/features.py, 29 unit tests green
- [x] Rule translator: Gemini 3.5 flash (minimal thinking) + 3.5-flash-lite hedge at 2.5s, compile budget counted from request arrival (<7.2s). Live: 23/25 paraphrases exact (2 harmless), 1-3.5s per 4-rule ruleset.
- [x] Night 0 replay passes locally (all 7 deliveries)
- [x] Deployed (Render free, Docker): https://ruet-hackathon-i7c1.onrender.com — Night 0 7/7, synthetic 288/289 (1 soft ordering-by-network check)
- [x] GitHub repo: https://github.com/Maruf-Raduan/ruet_hackathon (private; must be public or shared before 10:00 PM)
- [ ] Submission form filled

## Rule translation pipeline
1. Cache (sha256 of text; Night 0 texts pre-seeded in app/rule_cache.json).
2. Gemini gemini-3.5-flash (thinkingLevel minimal); hedge gemini-3.5-flash-lite at +2.5 s (uses GEMINI_API_KEY_2 if set); third try at +4.5 s. 429/5xx -> one retry after 0.4 s on the other key.
3. Only if every Gemini attempt fails: deterministic parser app/fallback.py (never cached, never overrides a valid Gemini result). Offline: 26/28 tuned set (2 misses = undefined-name only), 16/16 blind set. No-key server passes synthetic 289/289 + Night 0 7/7.
4. If the fallback also fails -> 422.

## Decisions
- Several matched rules (OFFICIAL organizer clarification): strictest decision (DECLINE>HOLD>APPROVE); reason_codes = reasons only of matched rules with the winning decision, eval order, dedup, ["NONE"] only if they give no other reason; matched_rules = all matched; freeze if any matched DECLINE rule has freeze. app/evaluator.py combine(), tests/test_combine.py.
- Duplicate detection compares the whole event except received_at (confirmed by organizer clarification).
- received_at is validated (present + timestamp format) like ts.

## Open questions
- (none; rule combining resolved by organizer clarification)

## Log
- 18:50 core service + features + compiler written; Night 0 passes locally; first commit.
- 19:40 spec-checker review: no deviations; fixed compile timeout (now from request arrival) and money-event error fallback. Synthetic 289/289 + Night 0 7/7 locally with live Gemini. Pushed. Waiting on Render deploy (user).
- 19:55 Render deploy verified: health ok, Night 0 7/7, synthetic 288/289 against public URL. TODO: uptime pinger, repo public before 22:00, deterministic fallback parser.
- 19:19 fallback parser + retry/second key pushed (0d12719). Local: no-key 289/289, with key 289/289 (one earlier run had a load-induced gap give-up on localhost). Re-verifying live.
- 19:30 live re-verify after fallback deploy: health ok, Night 0 7/7, synthetic 288/289 (only the soft network-order check), max latency 2.4 s.
- 19:46 load test (tests/load_grader.py) vs live: found+fixed real bug (queued burst events given up as STALE on 0.1-CPU host; 5a3134e pushed). After fix with warm keep-alive connections: 1 night 43/43, 2 simultaneous 86/86, 5 nights staggered 0.7s/1.5s 215/215, max latency 2.9s, no given-up events, no wrong balances. Cold-connection bursts of 150 from this network fail at TCP/TLS level (client-side), not in the service.
