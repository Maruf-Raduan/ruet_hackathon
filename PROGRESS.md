# PROGRESS (update after every milestone; read first when a new session starts)

Deadline: 10 Dec 2026, 10:00 PM BST.

## Status
- [x] Project skeleton (FastAPI, /health, /decide, per-session state) — app/main.py, app/engine.py
- [x] Validation + error codes — app/validation.py
- [x] Ordering buffer, duplicates, gap timeout, STALE_SEQ — engine.Session.submit/_drain/_gap_timer
- [x] Ledger + pipeline steps 1-7, verdicts, freeze, hold capacity
- [x] Facts & features — app/features.py, 29 unit tests green
- [~] Rule translator (Gemini over REST, app/compiler.py) — offline tests green, NOT yet tested live (needs GEMINI_API_KEY). Night 0 texts served from app/rule_cache.json.
- [x] Night 0 replay passes locally (all 7 deliveries)
- [ ] Deployed. Public URL: ?
- [ ] GitHub repo: ?
- [ ] Submission form filled

## Decisions
- Several matched rules -> most severe decision (DECLINE>HOLD>APPROVE); reason_codes = reasons of matched rules in eval order, dedup, NONE dropped unless nothing else. One function: app/evaluator.py combine().
- Duplicate detection compares the whole event except received_at.
- received_at is validated (present + timestamp format) like ts.

## Open questions
- How several matched non-stop rules combine into one decision (check Participant Guidelines).

## Log
- 18:50 core service + features + compiler written; Night 0 passes locally; first commit.
