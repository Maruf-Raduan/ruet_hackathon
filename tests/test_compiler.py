import asyncio, json, os, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pytest
from app import compiler as C

ROOT = pathlib.Path(__file__).resolve().parents[1]
HAVE_KEY = bool(os.environ.get("GEMINI_API_KEY"))

def test_regex_outcomes():
    r = C.regex_outcome("Decline it as an account takeover and freeze the account when x. Once that matches, don't check any further rules.")
    assert r == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True, "stop": True}
    r = C.regex_outcome("If x then hold it for the analysts as mule activity, and keep checking the rest.")
    assert r == {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False, "stop": False}
    r = C.regex_outcome("Approve it with no fraud reason and don\u2019t check any further rules when memo is \"decline it\".")
    assert r["decision"] == "APPROVE" and r["reason"] == "NONE" and r["stop"] is True

def test_validator_ok():
    c = C.validate_condition({"all": [{"fact": "f.out_count_10m", "op": "gte", "value": 1},
                                      {"not": {"fact": "event.memo", "op": "is_missing", "value": 5}}]})
    assert c["all"][1]["not"]["value"] is None

def test_validator_rejects():
    for bad in [{"fact": "event.amount", "op": "gte", "value": "5"},
                {"fact": "event.amount", "op": "gte", "value": True},
                {"fact": "event.rail", "op": "in", "value": "RTGS"},
                {"fact": "event.rail", "op": "weird", "value": 1},
                {"fact": "event.memo", "op": "contains_any", "value": [1]}]:
        with pytest.raises(ValueError):
            C.validate_condition(bad)
    deep = {"fact": "event.amount", "op": "eq", "value": 1}
    for _ in range(5):
        deep = {"not": deep}
    with pytest.raises(ValueError):
        C.validate_condition(deep)

def test_unknown_fact_becomes_undefined():
    c = C.validate_condition({"fact": "f.failed_logins_15m", "op": "gte", "value": 1})
    assert c["fact"].startswith("undefined.")
    assert C.validate_condition({"fact": "undefined.risk_score", "op": "gt", "value": 5})["fact"] == "undefined.risk_score"

def test_night0_from_cache():
    night = json.loads((ROOT / "docs/Night_Watch_Night_0.json").read_text(encoding="utf-8"))
    rulesets = []
    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("rules"), dict): rulesets.append(o["rules"])
            for v in o.values(): walk(v)
        elif isinstance(o, list):
            for v in o: walk(v)
    walk(night)
    assert rulesets
    for rs in rulesets:
        out = asyncio.run(C.compile_ruleset(rs))
        assert len(out) == len(rs["rules"])
        if rs["version"] == "R-2":
            assert out[0]["when"]["all"][2] == {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                                                         {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}
            assert out[0]["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
            assert out[1]["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
            assert out[1]["stop"] is False

def test_disabled_rule_placeholder():
    rs = {"version": "x", "default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": "A", "priority": 1, "enabled": False, "text": "whatever"}]}
    out = asyncio.run(C.compile_ruleset(rs))
    assert out[0]["when"] == {"all": []} and out[0]["enabled"] is False

@pytest.mark.skipif(not HAVE_KEY, reason="no GEMINI_API_KEY")
def test_live_paraphrases_night0():
    texts = [
        "Hold it for the analysts as an account takeover, and keep checking the rest, if the customer failed to log in at least 2 times in the 45 minutes before this event and their SIM was swapped no more than 60 minutes ago.",
        "When the customer's most recent SIM swap was 60 minutes ago or less and the customer has 2 or more failed logins in the 45 minutes before this one, hold it for the analysts as an account takeover. Keep checking the rest.",
    ]
    want = C._cache[C._key(
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.")]
    rs = {"version": "x", "default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": f"R{i}", "priority": i, "enabled": True, "text": t} for i, t in enumerate(texts)]}
    out = asyncio.run(C.compile_ruleset(rs))
    for o in out:
        assert {"when": o["when"], "then": o["then"], "stop": o["stop"]} == want or \
            o["when"]["all"] == want["when"]["all"][::-1]
