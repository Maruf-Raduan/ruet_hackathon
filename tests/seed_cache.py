"""Seed app/rule_cache.json with the Night 0 rules (compiled JSON from rule_language.txt 1.7)."""
import hashlib, json, pathlib
root = pathlib.Path(__file__).resolve().parents[1]
night = json.loads((root / "docs/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
ato02 = {"when": {"all": [
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    {"fact": "counterparty.is_new", "op": "eq", "value": True},
    {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
             {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
ato03 = {"when": {"all": [
    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}
out = {}
def walk(o):
    if isinstance(o, dict):
        if isinstance(o.get("rules"), dict):
            for r in o["rules"]["rules"]:
                out[hashlib.sha256(r["text"].encode()).hexdigest()] = ato03 if r["id"] == "R-ATO-03" else ato02
        for v in o.values(): walk(v)
    elif isinstance(o, list):
        for v in o: walk(v)
walk(night)
(root / "app/rule_cache.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
print(len(out), "entries")
