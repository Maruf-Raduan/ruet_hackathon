"""Self-checking synthetic nights for the Night Watch service.

usage: python tests/synthetic.py [--base URL] [-v] [--only substring]

Rules used are deliberately trivial:
  R-DECL (prio 10): amount >= 70000 -> DECLINE ACCOUNT_TAKEOVER, freeze, stop
  R-HOLD (prio 20): amount >= 50000 -> HOLD MULE_ACTIVITY, keep checking
Expected values are derived by hand from the spec (docs/problem_statement.txt).
"""
import argparse
import asyncio
import json
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx

TZ = timezone(timedelta(hours=6))
BASE_TS = datetime(2026, 12, 10, 22, 0, 0, tzinfo=TZ)

R_DECL = {"id": "R-DECL", "priority": 10, "enabled": True,
          "text": "If the amount is 70000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."}
R_HOLD = {"id": "R-HOLD", "priority": 20, "enabled": True,
          "text": "If the amount is 50000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."}


def ruleset(version, rules, default=("APPROVE", "NONE")):
    return {"version": version, "default": {"decision": default[0], "reason": default[1]}, "rules": rules}


RULES_BOTH = ruleset("R-1", [R_DECL, R_HOLD])
RULES_NONE = ruleset("R-0", [])

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def M(decision, codes, matched, bal, actions=None):
    return {"decision": decision, "reason_codes": codes, "matched_rules": matched,
            "actions": actions or [], "balance_after": bal}


def FREEZE(acc):
    return [{"type": "FREEZE", "account_id": acc}]


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+06:00")


RESULTS = []   # (ok, name)
LAT = []       # (latency, label, expect_slow)
VERBOSE = False


def cmp(exp_status, exp, status, body):
    if status != exp_status:
        return False
    if not isinstance(body, dict):
        return False
    g = dict(body)
    if "explanation" in g:
        expl = g.pop("explanation")
        if "decision" in exp and exp["decision"] != "ACK" and not isinstance(expl, str):
            return False
    elif "decision" in exp and exp["decision"] != "ACK":
        return False  # explanation required on money events
    g.pop("facts", None)
    if g.get("balance_after", 0) is None:
        g.pop("balance_after")
    return g == exp


def report(name, ok, req, exp, got, extra=""):
    RESULTS.append((ok, name))
    if ok:
        print(f"PASS {name}{extra}")
        if VERBOSE:
            print("     req: " + json.dumps(req)[:300])
    else:
        print(f"FAIL {name}{extra}")
        print("     request : " + (req if isinstance(req, str) else json.dumps(req))[:500])
        print("     expected: " + json.dumps(exp))
        print("     actual  : " + json.dumps(got))


class Svc:
    def __init__(self, base, client):
        self.base, self.c = base, client

    async def raw(self, content, label="", slow=False):
        t0 = time.perf_counter()
        try:
            r = await self.c.post(self.base + "/decide", content=content,
                                  headers={"content-type": "application/json"})
            try:
                body = r.json()
            except Exception:
                body = {"_raw": r.text[:200]}
            st = r.status_code
        except Exception as e:  # noqa
            st, body = -1, {"_exc": repr(e)}
        dt = time.perf_counter() - t0
        LAT.append((dt, label, slow))
        return st, body, dt

    async def send(self, ev, slow=False):
        return await self.raw(json.dumps(ev), f'{ev.get("type")}#{ev.get("seq")}', slow)


class Night:
    def __init__(self, svc, tag, accounts=None, rules=RULES_BOTH, cap=5, gap=1500):
        self.svc = svc
        self.sid = f"T-{tag}-{uuid.uuid4().hex[:6]}"
        self.tag = tag
        self.accounts = accounts or {"A-1": 100000}
        self.rules, self.cap, self.gap = rules, cap, gap

    def ts(self, seq, ts=None):
        return ts or iso(BASE_TS + timedelta(minutes=seq))

    def env(self, seq, typ, ts=None):
        t = self.ts(seq, ts)
        return {"session_id": self.sid, "seq": seq, "type": typ, "ts": t, "received_at": t}

    @staticmethod
    def cust(acc):
        n = acc.split("-")[1]
        return {"id": f"C-{n}", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
                "home_geo": "Dhaka", "account_age_days": 1000, "last_active_days": 1}

    def start(self):
        e = self.env(1, "SESSION_START", iso(BASE_TS))
        e["config"] = {
            "night_start": iso(BASE_TS), "night_end": iso(BASE_TS + timedelta(hours=6)),
            "hold_capacity_per_hour": self.cap, "gap_timeout_ms": self.gap,
            "accounts": [{"account_id": a, "customer_id": f"C-{a.split('-')[1]}", "balance": b}
                         for a, b in self.accounts.items()],
            "rules": self.rules}
        return e

    def transfer(self, seq, amount, acc="A-1", cp="X-9", rail="NPSB", ts=None):
        e = self.env(seq, "TRANSFER", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, rail=rail, device_id="D-1", geo="Dhaka",
                 counterparty={"account_id": cp, "bank": "Eastern Bank", "name": "Payee", "first_seen": None},
                 memo="m")
        return e

    def cashout(self, seq, amount, acc="A-1", ts=None):
        e = self.env(seq, "MFS_CASHOUT", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, agent_id="AG-1", geo="Dhaka")
        return e

    def card(self, seq, amount, acc="A-1", ts=None):
        e = self.env(seq, "CARD_TXN", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, card_id="CD-1",
                 merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="POS")
        return e

    def bill(self, seq, amount, acc="A-1", ts=None):
        e = self.env(seq, "BILL_PAY", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, biller_category="ELECTRICITY")
        return e

    def salary(self, seq, amount, acc="A-1", ts=None):
        e = self.env(seq, "SALARY_CREDIT", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, source="ACME")
        return e

    def remit(self, seq, amount, acc="A-1", ts=None):
        e = self.env(seq, "REMITTANCE_IN", ts)
        e.update(customer=self.cust(acc), account_id=acc, amount=amount, source_country="MY")
        return e

    def verdict(self, seq, ref, v, ts=None):
        e = self.env(seq, "ANALYST_VERDICT", ts)
        e.update(ref_seq=ref, verdict=v)
        return e

    def rules_update(self, seq, rs, ts=None):
        e = self.env(seq, "RULES_UPDATE", ts)
        e["rules"] = rs
        return e

    def end(self, seq, ts=None):
        return self.env(seq, "SESSION_END", ts)

    async def do(self, ev, exp, name=None, exp_status=200, slow=False):
        st, body, dt = await self.svc.send(ev, slow)
        nm = f'{self.tag}: {name or ev["type"] + "#" + str(ev["seq"])}'
        report(nm, cmp(exp_status, exp, st, body), ev, {"status": exp_status, **exp}, {"status": st, **body},
               f" ({dt*1000:.0f} ms)" if dt > 1 else "")
        return st, body

    async def open(self):
        await self.do(self.start(), ACK, "SESSION_START")


# ---------------------------------------------------------------- nights

async def t_validation(svc):
    n = Night(svc, "val", {"A-1": 100000, "A-2": 5000}, RULES_NONE)
    await n.open()

    async def bad(name, ev_or_raw, code, status=400):
        if isinstance(ev_or_raw, (bytes, str)):
            st, body, dt = await svc.raw(ev_or_raw, name)
            req = ev_or_raw
        else:
            st, body, dt = await svc.send(ev_or_raw)
            req = ev_or_raw
        report(f"val: {name}", st == status and body == {"error": code}, req,
               {"status": status, "error": code}, {"status": st, **(body if isinstance(body, dict) else {"body": body})})

    # MALFORMED_JSON
    for nm, raw in [("not json", "{not json"), ("truncated", '{"session_id": "x", '), ("array", "[1,2,3]"),
                    ("number", "42"), ("string", '"hello"'), ("null", "null"), ("true", "true"), ("empty body", "")]:
        await bad("MALFORMED_JSON " + nm, raw, "MALFORMED_JSON")

    def t():
        return n.transfer(2, 1000)

    # MISSING_FIELD: absent
    for f in ["session_id", "seq", "type", "ts", "customer", "account_id", "amount", "rail", "device_id", "geo",
              "counterparty"]:
        e = t()
        del e[f]
        await bad(f"MISSING_FIELD absent {f}", e, "MISSING_FIELD")
    # MISSING_FIELD: null
    for f in ["session_id", "seq", "ts", "customer", "account_id", "amount", "rail", "device_id", "geo",
              "counterparty"]:
        e = t()
        e[f] = None
        await bad(f"MISSING_FIELD null {f}", e, "MISSING_FIELD")
    e = t(); del e["counterparty"]["first_seen"]
    await bad("MISSING_FIELD counterparty.first_seen key absent", e, "MISSING_FIELD")
    e = t(); del e["counterparty"]["account_id"]
    await bad("MISSING_FIELD counterparty.account_id absent", e, "MISSING_FIELD")
    e = t(); del e["customer"]["id"]
    await bad("MISSING_FIELD customer.id absent", e, "MISSING_FIELD")
    e = n.cashout(2, 10); del e["agent_id"]
    await bad("MISSING_FIELD MFS agent_id absent", e, "MISSING_FIELD")
    e = n.card(2, 10); del e["merchant"]
    await bad("MISSING_FIELD CARD merchant absent", e, "MISSING_FIELD")
    e = n.card(2, 10); del e["card_id"]
    await bad("MISSING_FIELD CARD card_id absent", e, "MISSING_FIELD")
    e = n.bill(2, 10); e["biller_category"] = None
    await bad("MISSING_FIELD BILL biller_category null", e, "MISSING_FIELD")
    e = n.salary(2, 10); del e["source"]
    await bad("MISSING_FIELD SALARY source absent", e, "MISSING_FIELD")
    e = n.remit(2, 10); del e["source_country"]
    await bad("MISSING_FIELD REMIT source_country absent", e, "MISSING_FIELD")
    e = n.verdict(2, 1, "FRAUD"); del e["ref_seq"]
    await bad("MISSING_FIELD VERDICT ref_seq absent", e, "MISSING_FIELD")
    e = n.verdict(2, 1, "FRAUD"); del e["verdict"]
    await bad("MISSING_FIELD VERDICT verdict absent", e, "MISSING_FIELD")
    e = n.env(2, "LOGIN"); e.update(customer=n.cust("A-1"), device_id="D", geo="Dhaka")
    await bad("MISSING_FIELD LOGIN success absent", e, "MISSING_FIELD")
    e = n.env(2, "RULES_UPDATE")
    await bad("MISSING_FIELD RULES_UPDATE rules absent", e, "MISSING_FIELD")
    e = n.env(2, "SIM_SWAP")
    await bad("MISSING_FIELD SIM_SWAP customer absent", e, "MISSING_FIELD")

    # INVALID_FIELD
    for v in [0, -5, 1.5, "100", True, False, [5], {"a": 1}, 1e3 + 0.5]:
        e = t(); e["amount"] = v
        await bad(f"INVALID_FIELD amount={json.dumps(v)}", e, "INVALID_FIELD")
    for v in ["SWIFT", "npsb", "", 7, True]:
        e = t(); e["rail"] = v
        await bad(f"INVALID_FIELD rail={json.dumps(v)}", e, "INVALID_FIELD")
    for v in ["2026-12-10 22:02:00", "2026-12-10T22:02:00Z", "2026-12-10T22:02:00+00:00", "2026-12-10T22:02+06:00",
              "2026-13-40T22:02:00+06:00", "yesterday", "2026-12-10T22:02:00.000+06:00", "2026-12-10T25:02:00+06:00",
              12345, ""]:
        e = t(); e["ts"] = v
        await bad(f"INVALID_FIELD ts={json.dumps(v)}", e, "INVALID_FIELD")
    e = t(); e["received_at"] = "garbage"
    await bad("INVALID_FIELD received_at garbage", e, "INVALID_FIELD")
    for v in ["2", 0, -1, 1.5, True]:
        e = t(); e["seq"] = v
        await bad(f"INVALID_FIELD seq={json.dumps(v)}", e, "INVALID_FIELD")
    e = t(); e["session_id"] = 5
    await bad("INVALID_FIELD session_id=5", e, "INVALID_FIELD")
    e = t(); e["device_id"] = 5
    await bad("INVALID_FIELD device_id=5", e, "INVALID_FIELD")
    e = t(); e["account_id"] = 5
    await bad("INVALID_FIELD account_id=5", e, "INVALID_FIELD")
    e = t(); e["customer"] = "C-1"
    await bad("INVALID_FIELD customer is string", e, "INVALID_FIELD")
    e = t(); e["counterparty"] = []
    await bad("INVALID_FIELD counterparty is list", e, "INVALID_FIELD")
    e = t(); e["customer"]["segment"] = "VIP"
    await bad("INVALID_FIELD customer.segment bad enum", e, "INVALID_FIELD")
    e = t(); e["customer"]["age_band"] = "20-30"
    await bad("INVALID_FIELD customer.age_band bad enum", e, "INVALID_FIELD")
    e = t(); e["customer"]["avg_monthly_out"] = "x"
    await bad("INVALID_FIELD customer.avg_monthly_out string", e, "INVALID_FIELD")
    for v in ["MAYBE", "fraud", "", 1]:
        e = n.verdict(2, 1, v)
        await bad(f"INVALID_FIELD verdict={json.dumps(v)}", e, "INVALID_FIELD")
    for v in ["1", 1.5, True]:
        e = n.verdict(2, 1, "FRAUD"); e["ref_seq"] = v
        await bad(f"INVALID_FIELD ref_seq={json.dumps(v)}", e, "INVALID_FIELD")
    for v in ["NFC", "pos", ""]:
        e = n.card(2, 10); e["entry_mode"] = v
        await bad(f"INVALID_FIELD entry_mode={json.dumps(v)}", e, "INVALID_FIELD")
    e = n.env(2, "LOGIN"); e.update(customer=n.cust("A-1"), device_id="D", geo="Dhaka", success="yes")
    await bad("INVALID_FIELD LOGIN success='yes'", e, "INVALID_FIELD")
    e = n.salary(2, 0)
    await bad("INVALID_FIELD SALARY amount=0", e, "INVALID_FIELD")
    e = n.remit(2, -1)
    await bad("INVALID_FIELD REMIT amount=-1", e, "INVALID_FIELD")
    e = n.bill(2, 2.5)
    await bad("INVALID_FIELD BILL amount=2.5", e, "INVALID_FIELD")

    # UNKNOWN_TYPE
    for v in ["REFUND", "transfer", "", "Transfer "]:
        e = t(); e["type"] = v
        await bad(f"UNKNOWN_TYPE {json.dumps(v)}", e, "UNKNOWN_TYPE")

    # UNKNOWN_SESSION
    e = t(); e["session_id"] = "NO-SUCH-" + uuid.uuid4().hex
    await bad("UNKNOWN_SESSION transfer", e, "UNKNOWN_SESSION")
    e = n.env(2, "LOGIN"); e.update(customer=n.cust("A-1"), device_id="D", geo="Dhaka", success=True)
    e["session_id"] = "NO-SUCH-" + uuid.uuid4().hex
    await bad("UNKNOWN_SESSION login", e, "UNKNOWN_SESSION")
    e = n.end(2); e["session_id"] = "NO-SUCH-" + uuid.uuid4().hex
    await bad("UNKNOWN_SESSION session_end", e, "UNKNOWN_SESSION")

    # UNKNOWN_ACCOUNT
    e = t(); e["account_id"] = "A-999"
    await bad("UNKNOWN_ACCOUNT transfer", e, "UNKNOWN_ACCOUNT")
    e = n.cashout(2, 10, "A-1"); e["account_id"] = "A-999"
    await bad("UNKNOWN_ACCOUNT cashout", e, "UNKNOWN_ACCOUNT")
    e = n.card(2, 10); e["account_id"] = "X-1"
    await bad("UNKNOWN_ACCOUNT card", e, "UNKNOWN_ACCOUNT")
    e = n.bill(2, 10); e["account_id"] = "A-999"
    await bad("UNKNOWN_ACCOUNT bill", e, "UNKNOWN_ACCOUNT")
    e = n.salary(2, 10); e["account_id"] = "A-999"
    await bad("UNKNOWN_ACCOUNT salary", e, "UNKNOWN_ACCOUNT")
    e = n.remit(2, 10); e["account_id"] = "A-999"
    await bad("UNKNOWN_ACCOUNT remittance", e, "UNKNOWN_ACCOUNT")
    e = n.transfer(2, 10, rail="INTERNAL", cp="A-999")
    await bad("UNKNOWN_ACCOUNT INTERNAL counterparty", e, "UNKNOWN_ACCOUNT")

    # none of the invalid events took seq 2's turn: valid seq 2 answers at once, seq 3 then also.
    t0 = time.perf_counter()
    e = t(); e["memo"] = None
    await n.do(e, M("APPROVE", ["NONE"], [], 99000), "valid seq 2 after all invalid ones (memo null)")
    e = n.transfer(3, 1000); del e["memo"]
    await n.do(e, M("APPROVE", ["NONE"], [], 98000), "valid seq 3 (memo absent)")
    # INTERNAL ok to A-2
    await n.do(n.transfer(4, 1000, rail="INTERNAL", cp="A-2"), M("APPROVE", ["NONE"], [], 97000),
               "INTERNAL to known A-2")
    # unknown fields ignored
    e = n.transfer(5, 1000); e["zzz_extra"] = {"a": 1}
    await n.do(e, M("APPROVE", ["NONE"], [], 96000), "extra unknown field ignored")
    report("val: whole sequence of valid events was prompt", time.perf_counter() - t0 < 3, "-", "<3s", f"{time.perf_counter()-t0:.2f}s")
    await n.do(n.end(6), ACK, "SESSION_END")


async def t_noncash_types(svc):
    n = Night(svc, "ack", {"A-1": 50000}, RULES_NONE)
    await n.open()
    c = n.cust("A-1")
    e = n.env(2, "LOGIN"); e.update(customer=c, device_id="D1", geo="Dhaka", success=False)
    await n.do(e, ACK)
    e = n.env(3, "SIM_SWAP"); e.update(customer=c)
    await n.do(e, ACK)
    e = n.env(4, "DEVICE_CHANGE"); e.update(customer=c, old_device_id="D1", new_device_id="D2")
    await n.do(e, ACK)
    e = n.env(5, "PASSWORD_RESET"); e.update(customer=c, device_id="D2", method="SMS_OTP")
    await n.do(e, ACK)
    e = n.env(6, "BENEFICIARY_ADD"); e.update(customer=c, beneficiary={"account_id": "X-5", "bank": "B", "name": "N"})
    await n.do(e, ACK)
    # all money types, exact balances
    await n.do(n.transfer(7, 1000), M("APPROVE", ["NONE"], [], 49000))
    await n.do(n.cashout(8, 2000), M("APPROVE", ["NONE"], [], 47000))
    await n.do(n.card(9, 3000), M("APPROVE", ["NONE"], [], 44000))
    await n.do(n.bill(10, 4000), M("APPROVE", ["NONE"], [], 40000))
    await n.do(n.salary(11, 5000), M("APPROVE", ["NONE"], [], 45000))
    await n.do(n.remit(12, 6000), M("APPROVE", ["NONE"], [], 51000))
    await n.do(n.transfer(13, 51000), M("APPROVE", ["NONE"], [], 0), "debit exactly the whole balance")
    await n.do(n.transfer(14, 1), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 0), "1 Taka with 0 balance")
    await n.do(n.end(15), ACK)


async def t_funds_freeze(svc):
    n = Night(svc, "frz", {"A-1": 100000, "A-2": 100000}, RULES_BOTH)
    await n.open()
    await n.do(n.transfer(2, 150000), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 100000),
               "INSUFFICIENT_FUNDS beats rules (no freeze)")
    await n.do(n.transfer(3, 70000),
               M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], 100000, FREEZE("A-1")), "freeze rule fires at 70000")
    await n.do(n.transfer(4, 10), M("DECLINE", ["ACCOUNT_FROZEN"], [], 100000), "ACCOUNT_FROZEN transfer")
    await n.do(n.cashout(5, 10), M("DECLINE", ["ACCOUNT_FROZEN"], [], 100000), "ACCOUNT_FROZEN cashout")
    await n.do(n.card(6, 10), M("DECLINE", ["ACCOUNT_FROZEN"], [], 100000), "ACCOUNT_FROZEN card")
    await n.do(n.bill(7, 10), M("DECLINE", ["ACCOUNT_FROZEN"], [], 100000), "ACCOUNT_FROZEN bill")
    await n.do(n.salary(8, 500), M("APPROVE", ["NONE"], [], 100500), "SALARY_CREDIT credits frozen account")
    await n.do(n.remit(9, 500), M("APPROVE", ["NONE"], [], 101000), "REMITTANCE_IN credits frozen account")
    await n.do(n.transfer(10, 100000), M("DECLINE", ["ACCOUNT_FROZEN"], [], 101000),
               "frozen declines even a huge amount w/ funds")
    await n.do(n.transfer(11, 10, acc="A-2"), M("APPROVE", ["NONE"], [], 99990), "other account not frozen")
    # INTERNAL into frozen account still credits? (money in via transfer to frozen A-1)
    await n.do(n.transfer(12, 10, acc="A-2", rail="INTERNAL", cp="A-1"), M("APPROVE", ["NONE"], [], 99980),
               "INTERNAL to frozen A-1 approved")
    await n.do(n.salary(13, 1), M("APPROVE", ["NONE"], [], 101011), "frozen A-1 got the INTERNAL credit (101000+10+1)")
    # lone default-case: amount < 50000 approve with no match
    await n.do(n.transfer(14, 49999, acc="A-2"), M("APPROVE", ["NONE"], [], 49981), "below hold threshold approves")
    await n.do(n.transfer(15, 50000, acc="A-2"), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 49981), "50000 > 49981")
    await n.do(n.end(16), ACK)


async def t_funds_plain(svc):
    n = Night(svc, "fund", {"A-1": 100000}, RULES_NONE)
    await n.open()
    await n.do(n.transfer(2, 100001), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 100000))
    await n.do(n.transfer(3, 100000), M("APPROVE", ["NONE"], [], 0))
    await n.do(n.transfer(4, 1), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 0))
    await n.do(n.salary(5, 7), M("APPROVE", ["NONE"], [], 7))
    await n.do(n.transfer(6, 7), M("APPROVE", ["NONE"], [], 0))


async def t_rule_default(svc):
    n = Night(svc, "dflt", {"A-1": 100000}, ruleset("R-D", [], ("DECLINE", "ACCOUNT_TAKEOVER")))
    await n.open()
    await n.do(n.transfer(2, 100), M("DECLINE", ["ACCOUNT_TAKEOVER"], [], 100000), "default DECLINE applies")
    await n.do(n.salary(3, 100), M("APPROVE", ["NONE"], [], 100100), "money in ignores rules")
    n2 = Night(svc, "dflt2", {"A-1": 100000}, ruleset("R-D2", [], ("HOLD", "MULE_ACTIVITY")))
    await n2.open()
    await n2.do(n2.transfer(2, 100), M("HOLD", ["MULE_ACTIVITY"], [], 99900), "default HOLD reserves")
    # rules: both matching 50000..69999 -> only R-HOLD; 70000 -> stop
    n3 = Night(svc, "rl", {"A-1": 1000000})
    await n3.open()
    await n3.do(n3.transfer(2, 49999), M("APPROVE", ["NONE"], [], 950001), "no rule matches -> default")
    await n3.do(n3.transfer(3, 50000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 900001), "50000 boundary holds")
    await n3.do(n3.transfer(4, 69999), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 830002), "69999 holds")
    await n3.do(n3.transfer(5, 70000, acc="A-1"),
                M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], 830002, FREEZE("A-1")), "70000 declines+freezes (stop)")


async def t_duplicates(svc):
    n = Night(svc, "dup", {"A-1": 100000}, RULES_BOTH)
    await n.open()
    st1, b1 = await n.do(n.transfer(2, 1000), M("APPROVE", ["NONE"], [], 99000))
    st2, b2 = await n.do(n.transfer(3, 500000), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 99000))
    st3, b3 = await n.do(n.transfer(4, 60000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 39000))
    # RULES_UPDATE: default now DECLINE
    upd = ruleset("R-2", [], ("DECLINE", "ACCOUNT_TAKEOVER"))
    stu, bu = await n.do(n.rules_update(5, upd), ACK, "RULES_UPDATE")
    await n.do(n.transfer(6, 1000), M("DECLINE", ["ACCOUNT_TAKEOVER"], [], 39000), "update is live")

    async def dup(ev, st, body, name):
        s, b, dt = await svc.send(ev)
        report(f"dup: {name} identical status+body", s == st and b == body, ev, {"status": st, **body}, {"status": s, **b})

    await dup(n.transfer(2, 1000), st1, b1, "seq2 APPROVE after RULES_UPDATE")
    await dup(n.transfer(3, 500000), st2, b2, "seq3 INSUFFICIENT_FUNDS")
    await dup(n.transfer(4, 60000), st3, b3, "seq4 HOLD")
    await dup(n.rules_update(5, upd), stu, bu, "seq5 RULES_UPDATE")
    # same-seq duplicate with different received_at only: documented 'same payload' - treat as duplicate
    e = n.transfer(2, 1000); e["received_at"] = iso(BASE_TS + timedelta(minutes=2, seconds=7))
    s, b, _ = await svc.send(e)
    report("dup: seq2 with different received_at only (soft: dup or 409)", (s, b) == (st1, b1) or (s == 409 and b == {"error": "PAYLOAD_MISMATCH"}),
           e, "dup or mismatch", {"status": s, **b})
    # duplicate of SESSION_START
    s, b, _ = await svc.send(n.start())
    report("dup: SESSION_START duplicate -> same ACK", s == 200 and b == ACK, n.start(), ACK, {"status": s, **b})
    # payload mismatches
    for name, ev in [("seq2 amount differs", n.transfer(2, 2000)),
                     ("seq2 different type", n.cashout(2, 1000)),
                     ("seq3 different account", n.transfer(3, 500000, acc="A-1", cp="X-10")),
                     ("seq5 different rules", n.rules_update(5, RULES_BOTH)),
                     ("seq6 now a SESSION_END", n.end(6))]:
        s, b, _ = await svc.send(ev)
        report(f"dup: PAYLOAD_MISMATCH {name}", s == 409 and b == {"error": "PAYLOAD_MISMATCH"}, ev,
               {"status": 409, "error": "PAYLOAD_MISMATCH"}, {"status": s, **b})
    e = n.start(); e["config"]["hold_capacity_per_hour"] = 99
    s, b, _ = await svc.send(e)
    report("dup: PAYLOAD_MISMATCH seq1 config differs", s == 409 and b == {"error": "PAYLOAD_MISMATCH"}, e,
           {"status": 409, "error": "PAYLOAD_MISMATCH"}, {"status": s, **b})
    # nothing changed: next event balance intact
    await n.do(n.transfer(7, 100), M("DECLINE", ["ACCOUNT_TAKEOVER"], [], 39000), "state unchanged after dups/mismatch")
    # duplicate of verdict / duplicate does not double-apply
    await n.do(n.verdict(8, 4, "FRAUD"), ACK, "verdict FRAUD releases hold 60000")
    s, b, _ = await svc.send(n.verdict(8, 4, "FRAUD"))
    report("dup: verdict dup -> ACK", s == 200 and b == ACK, "dup verdict", ACK, {"status": s, **b})
    await n.do(n.salary(9, 1), M("APPROVE", ["NONE"], [], 99001), "released exactly once (39000+60000+1)")
    # duplicate of a money-in must not credit twice
    s, b, _ = await svc.send(n.salary(9, 1))
    report("dup: salary dup not re-credited (same body)", s == 200 and b.get("balance_after") == 99001, "dup salary", 99001, b)
    await n.do(n.salary(10, 1), M("APPROVE", ["NONE"], [], 99002), "balance after dup")


async def t_gap(svc):
    n = Night(svc, "gap", {"A-1": 100000}, RULES_NONE)
    await n.open()
    await n.do(n.transfer(2, 1000), M("APPROVE", ["NONE"], [], 99000))
    # seq 3 dropped; seq 4 must be answered after ~1.5 s
    t0 = time.perf_counter()
    st, body, dt = await svc.send(n.transfer(4, 1000), slow=True)
    ok = cmp(200, M("APPROVE", ["NONE"], [], 98000), st, body) and 1.3 <= dt <= 3.0
    report("gap: seq4 answered after gap timeout (1.3s..3.0s) with correct balance", ok, n.transfer(4, 1000),
           "200 APPROVE bal 98000 after ~1.5s", {"status": st, **body, "elapsed_s": round(dt, 3)})
    # seq 5 should now be prompt
    t0 = time.perf_counter()
    st, body, dt = await svc.send(n.transfer(5, 1000))
    report("gap: seq5 immediate after skip", cmp(200, M("APPROVE", ["NONE"], [], 97000), st, body) and dt < 1.0,
           n.transfer(5, 1000), "200 bal 97000 <1s", {"status": st, **body, "elapsed_s": round(dt, 3)})
    await asyncio.sleep(4.2)
    late = n.transfer(3, 1000)
    st, body, dt = await svc.send(late)
    report("gap: late copy of dropped seq3 -> 409 STALE_SEQ", st == 409 and body == {"error": "STALE_SEQ"}, late,
           {"status": 409, "error": "STALE_SEQ"}, {"status": st, **body})
    # state unchanged by the stale event
    await n.do(n.transfer(6, 1000), M("APPROVE", ["NONE"], [], 96000), "stale event had no effect")
    # a different payload for a given-up seq: stale (or mismatch) -- soft
    late2 = n.transfer(3, 5)
    st, body, dt = await svc.send(late2)
    report("gap: late different payload for seq3 (soft: STALE_SEQ)", st == 409 and body.get("error") in ("STALE_SEQ", "PAYLOAD_MISMATCH"),
           late2, "409 STALE_SEQ", {"status": st, **body})

    # gap filled within the timeout: seq 4 held until seq 3 arrives 0.5 s later
    m = Night(svc, "gapfill", {"A-1": 100000}, RULES_NONE)
    await m.open()
    await m.do(m.transfer(2, 1000), M("APPROVE", ["NONE"], [], 99000))

    async def later():
        await asyncio.sleep(0.5)
        return await svc.send(m.transfer(3, 2000))
    r4, r3 = await asyncio.gather(svc.send(m.transfer(4, 3000)), later())
    report("gapfill: seq3 answered (bal 97000)", cmp(200, M("APPROVE", ["NONE"], [], 97000), r3[0], r3[1]), m.transfer(3, 2000),
           M("APPROVE", ["NONE"], [], 97000), {"status": r3[0], **r3[1]})
    report("gapfill: seq4 processed after seq3 (bal 94000) and held ~0.5s", cmp(200, M("APPROVE", ["NONE"], [], 94000), r4[0], r4[1]) and 0.4 <= r4[2] < 1.4,
           m.transfer(4, 3000), M("APPROVE", ["NONE"], [], 94000), {"status": r4[0], **r4[1], "elapsed_s": round(r4[2], 3)})

    # multi-gap: seqs 3 and 4 dropped, 5 sent -> answer within ~1.5 s (not 3 s)
    g = Night(svc, "gap2", {"A-1": 100000}, RULES_NONE)
    await g.open()
    await g.do(g.transfer(2, 1000), M("APPROVE", ["NONE"], [], 99000))
    st, body, dt = await svc.send(g.transfer(5, 1000), slow=True)
    report("gap2: two consecutive dropped seqs, seq5 answered within 1.3..3.2 s", cmp(200, M("APPROVE", ["NONE"], [], 98000), st, body) and 1.3 <= dt <= 3.2,
           g.transfer(5, 1000), "200 bal 98000", {"status": st, **body, "elapsed_s": round(dt, 3)})
    # invalid event for a seq does not take its turn
    st, body, _ = await svc.send({**g.transfer(6, 1000), "amount": 0})
    report("gap2: invalid seq6 -> 400", st == 400 and body == {"error": "INVALID_FIELD"}, "amount 0", "400 INVALID_FIELD", {"status": st, **body})
    await g.do(g.transfer(6, 1000), M("APPROVE", ["NONE"], [], 97000), "valid seq6 after invalid one")


async def t_ooo(svc):
    n = Night(svc, "ooo", {"A-1": 100000}, RULES_NONE)
    await n.open()
    order = [5, 3, 6, 4, 2]
    done = []

    async def one(seq, delay):
        await asyncio.sleep(delay)
        r = await svc.send(n.transfer(seq, 1000))
        done.append(seq)
        return seq, r
    res = await asyncio.gather(*[one(s, 0.05 * i) for i, s in enumerate(order)])
    for seq, (st, body, dt) in sorted(res):
        exp = M("APPROVE", ["NONE"], [], 100000 - 1000 * (seq - 1))
        report(f"ooo: seq{seq} processed in seq order (bal {exp['balance_after']})", cmp(200, exp, st, body),
               n.transfer(seq, 1000), exp, {"status": st, **body}, f" ({dt*1000:.0f} ms)")
    report("ooo: answers returned in seq order (soft)", done == sorted(done), "-", sorted(done), done)
    # held until predecessor: a later seq 7 answered only after 8 arrives? (7 arrives first with SESSION_END after)
    r = await asyncio.gather(svc.send(n.end(8)), svc.send(n.transfer(7, 1000)))
    report("ooo: seq7 bal 94000", cmp(200, M("APPROVE", ["NONE"], [], 94000), r[1][0], r[1][1]), "-", "bal 94000", r[1][1])
    report("ooo: seq8 SESSION_END ACK", cmp(200, ACK, r[0][0], r[0][1]), "-", ACK, r[0][1])


async def t_concurrency(svc):
    n = Night(svc, "conc", {"A-1": 100000, "A-2": 0}, RULES_NONE)
    await n.open()
    seqs = list(range(2, 32))
    random.shuffle(seqs)
    t0 = time.perf_counter()
    res = await asyncio.gather(*[svc.send(n.transfer(s, 4000)) for s in seqs])
    total = time.perf_counter() - t0
    byseq = dict(zip(seqs, res))
    bad = 0
    approved = 0
    for s in sorted(byseq):
        st, body, dt = byseq[s]
        k = s - 1
        if k <= 25:
            exp = M("APPROVE", ["NONE"], [], 100000 - 4000 * k)
        else:
            exp = M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 0)
        ok = cmp(200, exp, st, body)
        approved += body.get("decision") == "APPROVE"
        if not ok:
            bad += 1
            report(f"conc: seq{s}", False, n.transfer(s, 4000), exp, {"status": st, **body})
    report("conc: 30 concurrent TRANSFERs: all 30 answers exact (25 APPROVE bal 96000..0, 5 INSUFFICIENT_FUNDS)", bad == 0, "30x transfer 4000", "see above", f"{bad} wrong", f" (total {total:.2f}s)")
    report("conc: exactly 25 approvals (no overdraft)", approved == 25, "-", 25, approved)
    await n.do(n.salary(32, 1), M("APPROVE", ["NONE"], [], 1), "final balance exact (0 + 1)")

    # mixed: concurrent debits on one account with holds + verdict later
    m = Night(svc, "conc2", {"A-1": 1000000}, RULES_BOTH, cap=100)
    await m.open()
    amounts = {s: (60000 if s % 3 == 0 else 1000) for s in range(2, 32)}
    seqs = list(range(2, 32)); random.shuffle(seqs)
    res = await asyncio.gather(*[svc.send(m.transfer(s, amounts[s])) for s in seqs])
    byseq = dict(zip(seqs, res))
    bal = 1000000
    bad = 0
    for s in sorted(byseq):
        a = amounts[s]
        bal -= a
        exp = M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], bal) if a == 60000 else M("APPROVE", ["NONE"], [], bal)
        st, body, dt = byseq[s]
        if not cmp(200, exp, st, body):
            bad += 1
            report(f"conc2: seq{s}", False, m.transfer(s, a), exp, {"status": st, **body})
    report("conc2: 30 concurrent mixed APPROVE/HOLD exact", bad == 0, "-", "see above", f"{bad} wrong")


async def t_hold_capacity(svc):
    n = Night(svc, "cap", {"A-1": 1000000}, RULES_BOTH, cap=1)
    await n.open()
    T = lambda h, m: iso(datetime(2026, 12, 10, h, m, 0, tzinfo=TZ)) if h < 24 else iso(datetime(2026, 12, 11, h - 24, m, 0, tzinfo=TZ))
    await n.do(n.transfer(2, 50000, ts=T(22, 10)), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 950000), "22h first hold uses capacity")
    await n.do(n.transfer(3, 50000, ts=T(22, 20)), M("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 900000),
               "22h second HOLD -> APPROVE HOLD_CAPACITY_EXCEEDED, debits")
    await n.do(n.verdict(4, 2, "LEGIT", ts=T(22, 30)), ACK, "verdict resolves hold 2")
    await n.do(n.transfer(5, 50000, ts=T(22, 59)), M("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 850000),
               "capacity does not return after resolution (22:59)")
    await n.do(n.transfer(6, 50000, ts=T(23, 0)), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 800000), "23:00:00 new hour: HOLD")
    await n.do(n.transfer(7, 50000, ts=T(23, 30)), M("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 750000), "23h second")
    await n.do(n.transfer(8, 1000, ts=T(23, 40)), M("APPROVE", ["NONE"], [], 749000), "non-hold unaffected")
    await n.do(n.transfer(9, 50000, ts=T(24, 0)), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 699000), "00:00 next day new hour: HOLD")
    # HCE-approved does not consume capacity; freeze decline not hold
    m = Night(svc, "cap2", {"A-1": 1000000}, RULES_BOTH, cap=2)
    await m.open()
    await m.do(m.transfer(2, 50000, ts=T(22, 5)), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 950000))
    await m.do(m.transfer(3, 50000, ts=T(22, 6)), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 900000))
    await m.do(m.transfer(4, 50000, ts=T(22, 7)), M("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 850000), "cap 2 exhausted")
    await m.do(m.transfer(5, 70000, ts=T(22, 8)), M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], 850000, FREEZE("A-1")),
               "DECLINE not limited by capacity")
    # cap 0
    z = Night(svc, "cap0", {"A-1": 100000}, RULES_BOTH, cap=0)
    await z.open()
    await z.do(z.transfer(2, 50000, ts=T(22, 5)), M("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-HOLD"], 50000), "capacity 0")


async def t_verdicts(svc):
    n = Night(svc, "vrd", {"A-1": 200000, "A-2": 10000}, RULES_BOTH, cap=10)
    await n.open()
    await n.do(n.transfer(2, 60000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 140000), "HOLD 60000 reserves")
    await n.do(n.verdict(3, 2, "FRAUD"), ACK, "FRAUD verdict")
    await n.do(n.transfer(4, 1000), M("APPROVE", ["NONE"], [], 199000), "FRAUD released the 60000 (140000+60000-1000)")
    await n.do(n.transfer(5, 60000, rail="INTERNAL", cp="A-2"), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 139000), "INTERNAL HOLD")
    await n.do(n.salary(6, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 10001), "held INTERNAL does not credit receiver yet")
    await n.do(n.verdict(7, 5, "LEGIT"), ACK, "LEGIT verdict on INTERNAL hold")
    await n.do(n.salary(8, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 70002), "LEGIT credits receiver (10001+60000+1)")
    await n.do(n.salary(9, 1), M("APPROVE", ["NONE"], [], 139001), "LEGIT captured: sender stays debited")
    await n.do(n.transfer(10, 1000), M("APPROVE", ["NONE"], [], 138001), "plain approve")
    await n.do(n.verdict(11, 10, "FRAUD"), ACK, "FRAUD on non-HOLD (approved)")
    await n.do(n.transfer(12, 1000), M("APPROVE", ["NONE"], [], 137001), "no refund for approved event (138001-1000)")
    await n.do(n.verdict(13, 5, "FRAUD"), ACK, "FRAUD on already-LEGIT-resolved hold")
    await n.do(n.salary(14, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 70003), "no clawback of receiver")
    await n.do(n.transfer(15, 1000), M("APPROVE", ["NONE"], [], 136001), "no further release for sender")
    await n.do(n.transfer(16, 2000, rail="INTERNAL", cp="A-2"), M("APPROVE", ["NONE"], [], 134001), "INTERNAL approved")
    await n.do(n.salary(17, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 72004), "INTERNAL approved credits receiver immediately")
    await n.do(n.transfer(18, 60000, rail="INTERNAL", cp="A-2"), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 74001), "INTERNAL HOLD #2")
    await n.do(n.verdict(19, 18, "FRAUD"), ACK, "FRAUD on INTERNAL hold")
    await n.do(n.salary(20, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 72005), "FRAUD: receiver not credited")
    await n.do(n.transfer(21, 1000), M("APPROVE", ["NONE"], [], 133001), "FRAUD: sender released (74001+60000-1000)")
    await n.do(n.verdict(22, 999, "FRAUD"), ACK, "verdict for never-seen ref_seq")
    await n.do(n.verdict(23, 23, "LEGIT"), ACK, "verdict referencing itself")
    await n.do(n.verdict(24, 3, "LEGIT"), ACK, "verdict on a verdict")
    await n.do(n.verdict(25, 1, "LEGIT"), ACK, "verdict on SESSION_START")
    await n.do(n.verdict(26, 400, "LEGIT"), ACK, "verdict for future seq")
    # the future seq is later used: a LEGIT earlier must not have effect
    await n.do(n.transfer(27, 1000), M("APPROVE", ["NONE"], [], 132001), "state still exact")
    # verdict on a LEGIT, then a hold resolved by repeat verdict
    await n.do(n.transfer(28, 60000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 72001), "HOLD for repeat verdict test")
    await n.do(n.verdict(29, 28, "LEGIT"), ACK)
    await n.do(n.verdict(30, 28, "LEGIT"), ACK, "repeat LEGIT")
    await n.do(n.verdict(31, 28, "FRAUD"), ACK, "FRAUD after LEGIT")
    await n.do(n.salary(32, 1), M("APPROVE", ["NONE"], [], 72002), "hold captured once: 72001+1")

    # LEGIT on non-INTERNAL hold doesn't credit anyone; hold declined verdict
    m = Night(svc, "vrd2", {"A-1": 300000, "A-2": 0}, RULES_BOTH, cap=10)
    await m.open()
    await m.do(m.transfer(2, 60000, cp="A-2"), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 240000), "NPSB to A-2 id (not INTERNAL) HOLD")
    await m.do(m.verdict(3, 2, "LEGIT"), ACK)
    await m.do(m.salary(4, 1, acc="A-2"), M("APPROVE", ["NONE"], [], 1), "non-INTERNAL LEGIT does not credit A-2")
    await m.do(m.transfer(5, 300000), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 240000), "INSUFFICIENT decline")
    await m.do(m.verdict(6, 5, "LEGIT"), ACK, "verdict on DECLINE")
    await m.do(m.transfer(7, 60000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 180000))
    # hold reserved funds count against available balance
    await m.do(m.transfer(8, 190000), M("DECLINE", ["INSUFFICIENT_FUNDS"], [], 180000), "held amount unavailable")
    await m.do(m.verdict(9, 7, "FRAUD"), ACK)
    await m.do(m.transfer(10, 240000), M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], 240000, FREEZE("A-1")), "after release 240000 available; rule declines")
    # verdict on frozen account's hold
    await m.do(m.verdict(11, 10, "LEGIT"), ACK, "verdict on DECLINE with freeze")
    await m.do(m.transfer(12, 1), M("DECLINE", ["ACCOUNT_FROZEN"], [], 240000))


async def t_isolation(svc):
    nights = [Night(svc, f"iso{i}", {"A-1": 100000 * (i + 1), "A-2": 5000}, RULES_BOTH if i != 1 else RULES_NONE) for i in range(3)]
    await asyncio.gather(*[nn.open() for nn in nights])

    async def run(i, nn):
        bad = []
        # same seqs/accounts across sessions; session 0 gets frozen at seq 5
        seqs = list(range(2, 12))
        random.shuffle(seqs)

        def ev(s):
            if i == 0 and s == 5:
                return nn.transfer(s, 70000), M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], None, FREEZE("A-1"))
            return nn.transfer(s, 1000), None
        # expected computed in seq order
        bal = 100000 * (i + 1)
        frozen = False
        exps = {}
        for s in range(2, 12):
            if i == 0 and s == 5:
                exps[s] = M("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-DECL"], bal, FREEZE("A-1")); frozen = True
            elif frozen:
                exps[s] = M("DECLINE", ["ACCOUNT_FROZEN"], [], bal)
            else:
                bal -= 1000
                exps[s] = M("APPROVE", ["NONE"], [], bal)
        evs = {s: (nn.transfer(s, 70000) if (i == 0 and s == 5) else nn.transfer(s, 1000)) for s in seqs}
        res = await asyncio.gather(*[svc.send(evs[s]) for s in seqs])
        for s, (st, body, dt) in zip(seqs, res):
            if not cmp(200, exps[s], st, body):
                bad.append((s, evs[s], exps[s], {"status": st, **body}))
        return i, bad
    out = await asyncio.gather(*[run(i, nn) for i, nn in enumerate(nights)])
    for i, bad in out:
        report(f"iso: session {i} concurrent with others, all 10 answers exact", not bad, bad[0][1] if bad else "-",
               bad[0][2] if bad else "-", bad[0][3] if bad else "-")
    # other sessions unaffected by session 0's freeze
    await nights[1].do(nights[1].transfer(12, 1000), M("APPROVE", ["NONE"], [], 200000 - 10000 - 1000), "session 1 not frozen")
    await nights[0].do(nights[0].transfer(12, 1000), M("DECLINE", ["ACCOUNT_FROZEN"], [], 100000 - 3000), "session 0 frozen")
    # same session_id nothing shared: verdict ref in other session does nothing; rules isolation
    await nights[2].do(nights[2].transfer(12, 50000), M("HOLD", ["MULE_ACTIVITY"], ["R-HOLD"], 300000 - 10000 - 50000), "session 2 has rules")
    await nights[1].do(nights[1].transfer(13, 50000), M("APPROVE", ["NONE"], [], 200000 - 10000 - 1000 - 50000), "session 1 has no rules")


async def main():
    global VERBOSE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("-v", action="store_true")
    ap.add_argument("--only", default=None)
    a = ap.parse_args()
    VERBOSE = a.v
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
    async with httpx.AsyncClient(timeout=15, limits=limits) as client:
        svc = Svc(a.base.rstrip("/"), client)
        try:
            r = await client.get(a.base.rstrip("/") + "/health")
            report("health: GET /health 200 {'status':'ok'}", r.status_code == 200 and r.json() == {"status": "ok"}, "GET /health",
                   {"status": 200, "body": {"status": "ok"}}, {"status": r.status_code, "body": r.text})
        except Exception as e:  # noqa
            print("cannot reach service:", e)
            sys.exit(2)
        tests = [t_validation, t_noncash_types, t_funds_freeze, t_funds_plain, t_rule_default, t_duplicates,
                 t_gap, t_ooo, t_concurrency, t_hold_capacity, t_verdicts, t_isolation]
        if a.only:
            tests = [t for t in tests if a.only in t.__name__]

        async def guarded(t):
            try:
                await t(svc)
            except Exception as e:  # noqa
                import traceback
                traceback.print_exc()
                report(f"{t.__name__}: crashed {e!r}", False, "-", "-", repr(e))
        # run nights concurrently (also exercises cross-session isolation)
        await asyncio.gather(*[guarded(t) for t in tests])

    npass = sum(1 for ok, _ in RESULTS if ok)
    mx = max(LAT, key=lambda x: x[0]) if LAT else (0, "", False)
    normal = [x for x in LAT if not x[2]]
    mxn = max(normal, key=lambda x: x[0]) if normal else mx
    over8 = [x for x in LAT if x[0] >= 8]
    print("\n==== summary ====")
    print(f"requests: {len(LAT)}; max latency overall {mx[0]*1000:.0f} ms ({mx[1]}); max excluding intentional gap waits {mxn[0]*1000:.0f} ms ({mxn[1]})")
    if over8:
        print("LATENCY >= 8 s:", [(round(x[0], 2), x[1]) for x in over8])
    print("failed checks:")
    for ok, nm in RESULTS:
        if not ok:
            print("  - " + nm)
    print(f"PASS {npass}/{len(RESULTS)}")
    sys.exit(0 if npass == len(RESULTS) and not over8 else 1)


if __name__ == "__main__":
    asyncio.run(main())
