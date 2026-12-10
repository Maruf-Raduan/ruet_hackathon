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

## Decisions
- Several matched rules -> most severe decision (DECLINE>HOLD>APPROVE); reason_codes = reasons of matched rules in eval order, dedup, NONE dropped unless nothing else. One function: app/evaluator.py combine().
- Duplicate detection compares the whole event except received_at.
- received_at is validated (present + timestamp format) like ts.

## Open questions
- How several matched non-stop rules combine into one decision (check Participant Guidelines).

## Log
- 18:50 core service + features + compiler written; Night 0 passes locally; first commit.
- 19:40 spec-checker review: no deviations; fixed compile timeout (now from request arrival) and money-event error fallback. Synthetic 289/289 + Night 0 7/7 locally with live Gemini. Pushed. Waiting on Render deploy (user).
- 19:55 Render deploy verified: health ok, Night 0 7/7, synthetic 288/289 against public URL. TODO: uptime pinger, repo public before 22:00, deterministic fallback parser.
