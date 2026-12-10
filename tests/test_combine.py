"""combine(): organizer clarification on several matched rules."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.engine import Session  # noqa: E402
from app.evaluator import combine  # noqa: E402

DEFAULT = {"decision": "APPROVE", "reason": "NONE"}


def rule(rid, decision, reason, freeze=False, prio=10, stop=False, when=None):
    return {"id": rid, "priority": prio, "enabled": True,
            "when": when or {"all": []},
            "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


def test_hold_and_decline_only_decline_reason():
    m = [rule("H", "HOLD", "ACCOUNT_TAKEOVER"), rule("D", "DECLINE", "MULE_ACTIVITY")]
    assert combine(m, DEFAULT) == ("DECLINE", ["MULE_ACTIVITY"])


def test_two_declines_both_reasons_in_order():
    m = [rule("D1", "DECLINE", "CARD_TESTING"), rule("H", "HOLD", "ACCOUNT_TAKEOVER"),
         rule("D2", "DECLINE", "MULE_ACTIVITY")]
    assert combine(m, DEFAULT) == ("DECLINE", ["CARD_TESTING", "MULE_ACTIVITY"])


def test_dedup_and_none_handling():
    m = [rule("D1", "DECLINE", "NONE"), rule("D2", "DECLINE", "MULE_ACTIVITY"),
         rule("D3", "DECLINE", "MULE_ACTIVITY")]
    assert combine(m, DEFAULT) == ("DECLINE", ["MULE_ACTIVITY"])
    m = [rule("H", "HOLD", "NONE"), rule("A", "APPROVE", "CARD_TESTING")]
    assert combine(m, DEFAULT) == ("HOLD", ["NONE"])


def test_no_match_uses_default():
    assert combine([], {"decision": "HOLD", "reason": "MULE_ACTIVITY"}) == ("HOLD", ["MULE_ACTIVITY"])


def _session(rules, balance=100000):
    s = Session("S-T", {"gap_timeout_ms": 1500, "hold_capacity_per_hour": 5,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
                        "rules": {"default": DEFAULT}})
    s.rules = rules
    return s


EV = {"session_id": "S-T", "seq": 2, "type": "BILL_PAY", "ts": "2026-12-10T23:00:00+06:00",
      "received_at": "2026-12-10T23:00:00+06:00", "account_id": "A-1", "amount": 1000,
      "biller_category": "GAS",
      "customer": {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10,
                   "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"}}


def test_pipeline_matched_rules_all_and_freeze_from_any_decline():
    s = _session([rule("H", "HOLD", "ACCOUNT_TAKEOVER", prio=10),
                  rule("D", "DECLINE", "MULE_ACTIVITY", freeze=True, prio=20)])
    body = s._money(dict(EV))
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["matched_rules"] == ["H", "D"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert body["balance_after"] == 100000
