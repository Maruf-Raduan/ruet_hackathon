"""English -> compiled rule translator (Gemini over REST + validator + regex cross-check).

Interface used by the engine:
    async def compile_ruleset(ruleset: dict) -> list[dict]
    class CompilationError(Exception)

The API key is read from GEMINI_API_KEY (never stored). Model from GEMINI_MODEL.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path

import httpx

from . import fallback as _fallback

log = logging.getLogger("compiler")

GEMINI_MODEL_DEFAULT = "gemini-3.5-flash"
CACHE_FILE = Path(__file__).with_name("rule_cache.json")
TOTAL_BUDGET_S = 6.6      # whole ruleset
CALL_TIMEOUT_S = 7.0      # single LLM call
FALLBACK_RESERVE_S = 0.25  # time kept back for the deterministic fallback parser


class CompilationError(Exception):
    pass


# --------------------------------------------------------------------------
# Keyword table
# --------------------------------------------------------------------------
BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days",
    "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add",
}

FEATURES = {
    "f.agents_90m", "f.bills_20m", "f.card_30m", "f.card_cnt_5m", "f.card_count_10m",
    "f.card_max_120m", "f.card_max_30m", "f.card_txn_15m", "f.cash_count_60m",
    "f.cash_max_45m", "f.cashouts_10m", "f.cp_senders_30m", "f.cust_amt_60m",
    "f.dev_big_60m", "f.dev_fail_30m", "f.dev_people_60m", "f.devices_60m", "f.failed_25m",
    "f.last_memo", "f.last_out_memo", "f.last_reset_method", "f.mins_since_device_change",
    "f.mins_since_fail", "f.mins_since_login", "f.mins_since_out", "f.mins_since_reset",
    "f.mins_since_sim_swap", "f.new_device", "f.out_cnt_60m", "f.out_new_sum_90m",
    "f.out_sum_30m_inc", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m",
    "f.small_card_10m", "f.tr_max_60m",
}
FEATURES |= {f"f.failed_logins_{n}m" for n in (20, 30, 45, 60)}
FEATURES |= {f"f.out_count_{n}m" for n in (10, 15, 20, 25, 30)}
FEATURES |= {f"f.out_sum_{n}m" for n in (15, 30, 60, 90)}
KEYWORDS = BUILTINS | FEATURES

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
MAX_DEPTH = 5

SYSTEM_PROMPT = r'''You translate one spoken English fraud rule of a bank into compiled JSON. Output ONLY one JSON object:
{"when": <condition>, "then": {"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": "<REASON>", "freeze": true|false}, "stop": true|false}
condition = {"fact": <keyword>, "op": <operator>, "value": <value>} | {"all":[cond,...]} | {"any":[cond,...]} | {"not": cond}
Operators: eq neq gt gte lt lte in not_in contains_any is_missing.
Do not invent anything. Translate exactly what the text says, nothing more, nothing less (no extra conditions, no purpose). Keep the children of all/any in the order of the text.

CONVENTIONS
- Boundaries map 1:1: "X or more"/"at least X" = gte; "no more than X"/"X or less" = lte; "more than X" = gt; "less than X" = lt.
- "is equal to"/"is" = eq; "is not equal to"/"is something other than" = neq.
- "it is not the case that <group>" = {"not": <group>} (one not over the whole group it covers).
- "is missing or null" = op is_missing with "value": null.
- "is one of A, B" = in with list of all elements in order (also for one element); "is none of ..." = not_in. "one of an empty list of values, which is never true" = in with []. "none of an empty list" = not_in with [].
- "contains any of these, ignoring case: "a", "b"" = contains_any with list of strings. Empty list stays [].
- "all of an empty list of conditions are met, which is always true" = {"all": []}; "any one of an empty list ... never true" = {"any": []}.
- "both X and Y", "all of these: ...", "three things: ..." = all. "either X or Y", "any one of these: ..." = any. Nest exactly as spoken.
- Numbers are plain digits (negative allowed) as JSON integers. "Taka"/"minutes" are units, ignore them. Whole numbers only.
- Typed values: "the number 1" = 1 (JSON number). 'the string "7000"' = "7000" (JSON string). true/false = JSON booleans, null = null. Unless a type is named, a number is a number, and quoted text is a string. Never convert types (a boolean compared with "the number 1" stays 1).
- Quoted strings are kept EXACTLY (case, spaces, Bangla, punctuation), without the outer quotes.
- Plain enum words map to the published value: rails NPSB, BEFTN, RTGS, INTERNAL ("sent by RTGS", "an internal transfer" -> event.rail eq "INTERNAL"); segments STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL ("elderly customers" -> event.customer.segment eq "ELDERLY"; "expat family customers" -> "EXPAT_FAMILY"); age bands "18-25","26-35","36-45","46-59","60+" ("aged 60 or more" -> event.customer.age_band eq "60+"); entry modes ONLINE, POS; verdicts FRAUD, LEGIT. Event types: "it's a transfer" -> event.type eq "TRANSFER"; MFS cash-out = MFS_CASHOUT, card payment = CARD_TXN, bill payment = BILL_PAY, salary credit = SALARY_CREDIT, incoming remittance = REMITTANCE_IN, login = LOGIN, device change = DEVICE_CHANGE, SIM swap = SIM_SWAP, password reset = PASSWORD_RESET, beneficiary add = BENEFICIARY_ADD, analyst verdict = ANALYST_VERDICT.
- OUTCOME words (fixed): decision: "approve it"=APPROVE, "hold it (for the analysts)"=HOLD, "decline it"=DECLINE. Reason: "as an account takeover"=ACCOUNT_TAKEOVER, "as mule activity"=MULE_ACTIVITY, "as a social engineering scam"=SOCIAL_ENGINEERING_SCAM, "as card testing"=CARD_TESTING, "as a dormant reactivation"=DORMANT_REACTIVATION, "with no fraud reason"=NONE. freeze true only if the text says "freeze the account", else false. stop true if "don't check any further rules", false if "keep checking the rest". The outcome can be at the start or the end of the text; it is never part of the condition.
- If the text mentions anything the keyword table does NOT define (a risk score, a count over an undefined window such as failed logins in 15 minutes, a field that does not exist), use a fact named "undefined.<words_with_underscores>" with the comparison as spoken. NEVER approximate with a real keyword. Only use a window listed in the table. A feature name with a window not listed is undefined.
- Every fact name must be one of: event.<dotted path from the event fields below>, a built-in, or a feature from the table (or "undefined.*").

KEYWORD TABLE
Event fields (read from the current event; missing if absent): event.type, event.amount (whole Taka), event.account_id, event.customer.id, event.customer.segment, event.customer.age_band, event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out (customer's average monthly outgoing amount), event.customer.home_geo, event.geo (where the event was made), event.device_id, event.rail (NPSB|BEFTN|RTGS|INTERNAL), event.memo (free text on a transfer or MFS cash-out), event.counterparty.account_id (payee account), event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen (date customer first paid payee, or null), event.agent_id (MFS agent), event.card_id, event.merchant.id, event.merchant.category (e.g. GROCERY), event.merchant.country (e.g. BD), event.entry_mode (ONLINE|POS), event.biller_category (e.g. ELECTRICITY), event.source (who paid the salary), event.source_country (remittance origin), event.success (login worked, boolean), event.old_device_id, event.new_device_id, event.method (password reset method e.g. SMS_OTP, CALL_CENTER), event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict (FRAUD|LEGIT).
Built-ins:
- account.balance: what the customer could still spend from the account just before this event (available balance).
- txn.hour: hour of day in Dhaka 0-23.
- txn.geo_is_home: boolean, whether the event's place equals the customer's home place.
- txn.amount_pct_of_monthly_avg: amount as a whole percent of the customer's average monthly outgoing amount.
- counterparty.is_new: boolean, a transfer to a payee this customer has never paid before.
- counterparty.first_seen_days: how many days ago the customer first paid this payee.
- counterparty.confirmed_fraud: boolean, analysts confirmed this payee as a fraudster.
- counterparty.mins_since_beneficiary_add: full minutes since the customer last added this payee as a beneficiary.
Features (f.*). "outgoing payments" = transfers, MFS cash-outs, card payments or bill payments. "earlier" = before this event; "current event counts/does not count" as stated.
- f.agents_90m: number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before (current event counts).
- f.bills_20m: number of earlier bill payments of the same account in the 20 minutes before.
- f.card_30m: number of earlier card payments of the same card in the 30 minutes before.
- f.card_cnt_5m: number of earlier card payments of the same card in the 5 minutes before.
- f.card_count_10m: number of earlier card payments of the same card in the 10 minutes before.
- f.card_txn_15m: number of earlier card payments of the same card in the 15 minutes before.
- f.card_max_120m: largest amount among earlier card payments of the same card in the 120 minutes before (current event also counts).
- f.card_max_30m: largest amount among earlier card payments of the same card in the 30 minutes before (current does not count).
- f.cash_count_60m: number of earlier MFS cash-outs of the same CUSTOMER in the 60 minutes before.
- f.cash_max_45m: largest amount among earlier MFS cash-outs of the same account in the 45 minutes before.
- f.cashouts_10m: number of earlier MFS cash-outs of the same account in the 10 minutes before.
- f.cp_senders_30m: number of different sender accounts among transfers to the same payee account in the 30 minutes before (current event also counts).
- f.cust_amt_60m: sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before.
- f.dev_big_60m: number of earlier transfers or MFS cash-outs of the same device with amount at least 10000 in the 60 minutes before.
- f.dev_fail_30m: number of earlier failed logins on the same device in the 30 minutes before.
- f.dev_people_60m: number of different customers among earlier logins or transfers on the same device in the 60 minutes before.
- f.devices_60m: number of different devices among earlier logins of the same customer in the 60 minutes before.
- f.failed_25m: number of earlier failed logins of the same customer in the 25 minutes before.
- f.failed_logins_20m / _30m / _45m / _60m: number of earlier failed logins of the same customer in the N minutes before (only N = 20, 30, 45, 60).
- f.last_memo: memo of the latest earlier transfer of the same account.
- f.last_out_memo: memo of the latest earlier transfer or MFS cash-out of the same account.
- f.last_reset_method: method of the latest earlier password reset of the same customer.
- f.mins_since_device_change: whole minutes since the customer's latest device change.
- f.mins_since_fail: whole minutes since the customer's latest failed login.
- f.mins_since_login: whole minutes since the customer's latest successful login.
- f.mins_since_out: whole minutes since the account's latest outgoing payment.
- f.mins_since_reset: whole minutes since the customer's latest password reset.
- f.mins_since_sim_swap: whole minutes since the customer's latest SIM swap ("SIM was swapped 60 minutes ago or less").
- f.new_device: the new device id of the customer's latest device change.
- f.out_cnt_60m: number of earlier outgoing payments of the same account in the 60 minutes before.
- f.out_count_10m / _15m / _20m / _25m / _30m: number of earlier outgoing payments of the same account in the N minutes before (only N = 10, 15, 20, 25, 30).
- f.out_new_sum_90m: sum of amounts of earlier transfers of the same account to never-paid-before payees in the 90 minutes before.
- f.out_sum_30m_inc: sum of amounts of outgoing payments of the same account in the 30 minutes before, INCLUDING this event ("including this one").
- f.out_sum_15m / _30m / _60m / _90m: sum of amounts of earlier outgoing payments of the same account in the N minutes before, NOT including this event (only N = 15, 30, 60, 90).
- f.payers_60m: number of different sender accounts among earlier transfers to the same payee account in the 60 minutes before (current event does not count).
- f.senders_15m: number of different sender accounts among transfers to the same payee account in the 15 minutes before (current event also counts).
- f.senders_to_cp_60m: number of different sender accounts among transfers to the same payee account in the 60 minutes before (current event also counts).
- f.small_card_10m: number of earlier card payments of the same card of at most 100 Taka in the 10 minutes before.
- f.tr_max_60m: largest amount among earlier transfers of the same account in the 60 minutes before.
Pick the single feature whose meaning (what is counted/summed, same key, window, include-current-or-not) matches exactly.

EXAMPLES
Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."
JSON: {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":true},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},"stop":true}
Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
JSON: {"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}
'''


# --------------------------------------------------------------------------
# Validation / normalisation
# --------------------------------------------------------------------------
def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _norm_fact(fact: str) -> str:
    if fact in KEYWORDS or fact.startswith("event.") or fact.startswith("undefined."):
        return fact
    log.warning("fact %r not in keyword table: marking undefined", fact)
    return "undefined." + re.sub(r"[^A-Za-z0-9_.]+", "_", fact)


def validate_condition(c, depth: int = 1):
    """Return a normalised copy of condition c or raise ValueError."""
    if depth > MAX_DEPTH:
        raise ValueError("nesting too deep")
    if not isinstance(c, dict):
        raise ValueError("condition not an object")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if len(c) != 1 or not isinstance(c[k], list):
            raise ValueError(f"bad {k}")
        return {k: [validate_condition(x, depth + 1) for x in c[k]]}
    if "not" in c:
        if len(c) != 1:
            raise ValueError("bad not")
        return {"not": validate_condition(c["not"], depth + 1)}
    if not {"fact", "op"} <= set(c):
        raise ValueError("leaf needs fact and op")
    fact, op = c["fact"], c["op"]
    if not isinstance(fact, str) or not fact:
        raise ValueError("bad fact")
    if op not in OPS:
        raise ValueError(f"bad op {op!r}")
    val = c.get("value")
    if op == "is_missing":
        val = None
    elif op in ("gt", "gte", "lt", "lte"):
        if not _is_int(val):
            raise ValueError(f"{op} needs integer value")
    elif op in ("in", "not_in"):
        if not isinstance(val, list):
            raise ValueError(f"{op} needs list")
    elif op == "contains_any":
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise ValueError("contains_any needs list of strings")
    else:  # eq / neq
        if isinstance(val, (list, dict)) or "value" not in c:
            raise ValueError("eq/neq needs scalar")
    return {"fact": _norm_fact(fact), "op": op, "value": val}


def validate_compiled(r: dict) -> dict:
    if not isinstance(r, dict) or "when" not in r or "then" not in r:
        raise ValueError("missing when/then")
    then = r["then"]
    if not isinstance(then, dict):
        raise ValueError("bad then")
    dec, reason = then.get("decision"), then.get("reason")
    if dec not in DECISIONS:
        raise ValueError(f"bad decision {dec!r}")
    if reason not in REASONS:
        raise ValueError(f"bad reason {reason!r}")
    freeze = bool(then.get("freeze", False)) if dec == "DECLINE" else False
    stop = r.get("stop")
    if not isinstance(stop, bool):
        raise ValueError("stop must be bool")
    return {"when": validate_condition(r["when"]),
            "then": {"decision": dec, "reason": reason, "freeze": freeze},
            "stop": stop}


# --------------------------------------------------------------------------
# Deterministic outcome extraction
# --------------------------------------------------------------------------
def _norm_text(t: str) -> str:
    t = unicodedata.normalize("NFC", t)
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return t


_DEC_RE = re.compile(r"\b(approve|hold|decline)\s+it\b", re.I)
_REASONS = [
    (re.compile(r"\bas an account takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bas mule activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bas a social engineering scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bas card testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bas a dormant reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bwith no fraud reason\b", re.I), "NONE"),
]
_FREEZE_RE = re.compile(r"\bfreeze the account\b", re.I)
_STOP_RE = re.compile(r"\b(?:do not|don't|dont)\s+check\s+any\s+further\s+rules\b", re.I)
_CONT_RE = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)


def regex_outcome(text: str) -> dict:
    """Return the unambiguous parts: keys decision, reason, freeze, stop (only when certain).
    Outcome phrases are matched outside double-quoted strings."""
    t = _norm_text(text)
    t = re.sub(r'"[^"]*"', '""', t)  # drop quoted values so memo words cannot confuse us
    out: dict = {}
    decs = {m.group(1).upper() + ("" if False else "") for m in _DEC_RE.finditer(t)}
    decs = {{"APPROVE": "APPROVE", "HOLD": "HOLD", "DECLINE": "DECLINE"}[d] for d in decs}
    if len(decs) == 1:
        out["decision"] = next(iter(decs))
    rs = {code for rx, code in _REASONS if rx.search(t)}
    if len(rs) == 1:
        out["reason"] = next(iter(rs))
    out["freeze"] = bool(_FREEZE_RE.search(t))
    s, c = bool(_STOP_RE.search(t)), bool(_CONT_RE.search(t))
    if s != c:
        out["stop"] = s
    return out


def apply_regex(compiled: dict, text: str) -> dict:
    ro = regex_outcome(text)
    th = compiled["then"]
    for k in ("decision", "reason"):
        if k in ro and ro[k] != th[k]:
            log.warning("regex override %s: %s -> %s", k, th[k], ro[k])
            th[k] = ro[k]
    th["freeze"] = ro["freeze"] and th["decision"] == "DECLINE"
    if "stop" in ro and ro["stop"] != compiled["stop"]:
        log.warning("regex override stop: %s -> %s", compiled["stop"], ro["stop"])
        compiled["stop"] = ro["stop"]
    return compiled


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------
_cache: dict[str, dict] = {}
_inflight: dict[str, asyncio.Future] = {}


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_cache() -> None:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        for k, v in data.items():
            _cache[k] = v
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        log.exception("could not load rule cache")


_load_cache()


# --------------------------------------------------------------------------
# Gemini call
# --------------------------------------------------------------------------
_client: httpx.AsyncClient | None = None
_no_thinking_cfg = False


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=CALL_TIMEOUT_S, limits=httpx.Limits(max_connections=50))
    return _client


def _extract_json(s: str):
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    return json.loads(s)


def _keys() -> list[str]:
    return [k for k in (os.environ.get("GEMINI_API_KEY"), os.environ.get("GEMINI_API_KEY_2")) if k]


async def _call_gemini(text: str, timeout: float, model: str | None = None, key_index: int = 0) -> dict:
    global _no_thinking_cfg
    keys = _keys()
    if not keys:
        raise CompilationError("GEMINI_API_KEY not set")
    key = keys[key_index % len(keys)]
    t_end = time.monotonic() + timeout
    model = model or os.environ.get("GEMINI_MODEL", GEMINI_MODEL_DEFAULT)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    gen = {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 2048}
    budget = os.environ.get("GEMINI_THINKING_BUDGET", "0")
    if budget != "" and not _no_thinking_cfg and "2.5" in model:
        gen["thinkingConfig"] = {"thinkingBudget": int(budget)}
    elif not _no_thinking_cfg and "gemini-3" in model:
        gen["thinkingConfig"] = {"thinkingLevel": os.environ.get("GEMINI_THINKING_LEVEL", "minimal")}
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": f'Text: "{text}"\nJSON:'}]}],
        "generationConfig": gen,
    }
    r = await _get_client().post(url, json=body, headers={"x-goog-api-key": key}, timeout=timeout)
    if r.status_code == 400 and "thinkingConfig" in gen:
        _no_thinking_cfg = True
        del gen["thinkingConfig"]
        r = await _get_client().post(url, json=body, headers={"x-goog-api-key": key},
                                     timeout=max(0.2, t_end - time.monotonic()))
    if r.status_code == 429 or r.status_code >= 500:
        # one retry with short backoff, on the other key when there is one
        log.warning("gemini HTTP %s on key %d; retrying once", r.status_code, key_index % len(keys))
        await asyncio.sleep(0.4)
        left = t_end - time.monotonic()
        if left < 0.5:
            raise CompilationError(f"gemini HTTP {r.status_code}, no time to retry")
        key = keys[(key_index + 1) % len(keys)]
        r = await _get_client().post(url, json=body, headers={"x-goog-api-key": key}, timeout=left)
    if r.status_code != 200:
        raise CompilationError(f"gemini HTTP {r.status_code}")
    j = r.json()
    try:
        parts = j["candidates"][0]["content"]["parts"]
        raw = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError) as e:
        raise CompilationError("gemini empty response") from e
    return _extract_json(raw)


async def _compile_text(text: str, deadline: float) -> dict:
    k = _key(text)
    if k in _cache:
        return copy.deepcopy(_cache[k])
    if k in _inflight:
        return copy.deepcopy(await asyncio.shield(_inflight[k]))
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    _inflight[k] = fut
    try:
        primary = os.environ.get("GEMINI_MODEL", GEMINI_MODEL_DEFAULT)
        backup = os.environ.get("GEMINI_BACKUP_MODEL", "gemini-3.5-flash-lite")
        plan = [(0.0, primary, 0), (2.5, backup, 1), (4.5, primary, 0)]
        start = time.monotonic()
        llm_deadline = deadline - FALLBACK_RESERVE_S

        async def attempt(delay, model, key_index):
            if delay:
                await asyncio.sleep(delay)
            remaining = llm_deadline - time.monotonic()
            if remaining < 0.5:
                raise CompilationError("no time left")
            raw = await _call_gemini(text, remaining, model, key_index)
            return apply_regex(validate_compiled(raw), text)

        tasks = [asyncio.create_task(attempt(d, m, ki)) for d, m, ki in plan] if _keys() else []
        last: Exception | None = None
        res = None
        try:
            pending = set(tasks)
            while pending and res is None:
                left = llm_deadline - time.monotonic()
                if left <= 0:
                    break
                done, pending = await asyncio.wait(pending, timeout=left,
                                                   return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    break
                for d in done:
                    if d.cancelled():
                        continue
                    e = d.exception()
                    if e is None:
                        res = d.result()
                        break
                    last = e
                    log.warning("compile attempt failed after %.2fs: %r", time.monotonic() - start, e)
        finally:
            for t in tasks:
                t.cancel()
        if not tasks:
            last = CompilationError("no GEMINI_API_KEY")
        if res is not None:
            _cache[k] = res
            fut.set_result(res)
            return copy.deepcopy(res)
        # Gemini failed: deterministic fallback (never cached, so Gemini is tried again next time)
        try:
            fb = apply_regex(validate_compiled(_fallback.parse_rule(text, regex_outcome)), text)
            log.warning("FALLBACK parser used for rule text (gemini failed: %r): %s", last,
                        json.dumps(fb, ensure_ascii=False))
            fut.set_result(fb)
            return copy.deepcopy(fb)
        except Exception as fe:  # noqa: BLE001
            log.warning("fallback parser failed too: %r", fe)
        err = CompilationError(f"cannot compile rule: {last!r}")
        fut.set_exception(err)
        fut.exception()  # mark retrieved
        raise err
    finally:
        _inflight.pop(k, None)


async def compile_ruleset(ruleset: dict, budget_s: float | None = None) -> list[dict]:
    total = TOTAL_BUDGET_S if budget_s is None else max(0.3, min(TOTAL_BUDGET_S, budget_s))
    deadline = time.monotonic() + total
    rules = ruleset.get("rules") or []

    async def one(rule: dict) -> dict:
        base = {"id": rule["id"], "priority": rule.get("priority", 0),
                "enabled": bool(rule.get("enabled", True))}
        if not base["enabled"]:
            return {**base, "when": {"all": []},
                    "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "stop": False}
        text = rule.get("text")
        if not isinstance(text, str) or not text.strip():
            raise CompilationError("empty rule text")
        c = await _compile_text(text, deadline)
        return {**base, **c}

    try:
        return list(await asyncio.wait_for(asyncio.gather(*(one(r) for r in rules)),
                                           timeout=total + 0.3))
    except asyncio.TimeoutError as e:
        raise CompilationError("compile timeout") from e
    except CompilationError:
        raise
    except Exception as e:  # noqa: BLE001
        raise CompilationError(repr(e)) from e
