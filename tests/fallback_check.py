"""Offline accuracy check of the deterministic fallback parser."""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.compiler import regex_outcome
from app.fallback import parse_rule
import compile_check as cc

cases = [(c[0], c[1], c[2], c[3]) for c in cc.CASES if len(c) >= 4]
n0 = json.load(open(os.path.join(os.path.dirname(__file__), "..", "docs", "Night_Watch_Night_0.json")))
ex = {"R-ATO-02": ({"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": True},
        {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
        {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, True),
      "R-ATO-03": ({"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
        {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, False)}
for d in n0["deliveries"]:
    e = d["event"]
    rs = e.get("rules") or e.get("config", {}).get("rules")
    if rs:
        for r in rs["rules"]:
            cases.append((r["text"],) + ex[r["id"]])
ok = 0
for text, when, then, stop in cases:
    try:
        got = parse_rule(text, regex_outcome)
        g = [got["when"], got["then"], got["stop"]]
    except Exception as e:
        g = "ERR " + repr(e)
    want = [when, then, stop]
    if json.dumps(g, sort_keys=True) == json.dumps(want, sort_keys=True):
        ok += 1
    else:
        print("MISMATCH:", text)
        print("  want", json.dumps(want, ensure_ascii=False))
        print("  got ", g if isinstance(g, str) else json.dumps(g, ensure_ascii=False))
print(f"{ok}/{len(cases)} exact")
