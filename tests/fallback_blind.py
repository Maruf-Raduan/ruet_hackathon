"""Blind paraphrases (not used to tune the parser). Prints exact-match score; undefined.* names are equivalent."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.compiler import regex_outcome
from app.fallback import parse_rule
H = {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}
D = {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
L = lambda f, o, v: {"fact": f, "op": o, "value": v}
C = [
 ("If 3 or more different accounts sent transfers to the same payee account in the 15 minutes before this event, counting this transfer, hold it for the analysts as mule activity, and keep checking the rest.", L("f.senders_15m", "gte", 3), H, False),
 ("Hold it for the analysts as mule activity and keep checking the rest when the largest transfer from this account in the 60 minutes before this one is more than 40000 Taka.", L("f.tr_max_60m", "gt", 40000), H, False),
 ("If the customer's last password reset was done by the method \"CALL_CENTER\", decline it as an account takeover, freeze the account, and don't check any further rules.", L("f.last_reset_method", "eq", "CALL_CENTER"), D, True),
 ("If the customer changed their device 30 minutes ago or less and the amount is more than 20000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules.", {"all": [L("f.mins_since_device_change", "lte", 30), L("event.amount", "gt", 20000)]}, D, True),
 ("If the account has been inactive for 365 days or more, hold it for the analysts as mule activity, and keep checking the rest.", L("event.customer.last_active_days", "gte", 365), H, False),
 ("If the payment is made away from the customer's home and the hour in Dhaka is less than 6, hold it for the analysts as mule activity and keep checking the rest.", {"all": [L("txn.geo_is_home", "eq", False), L("txn.hour", "lt", 6)]}, H, False),
 ("If the number of earlier bill payments from this account in the 20 minutes before this one is at least 4, hold it for the analysts as mule activity, and keep checking the rest.", L("f.bills_20m", "gte", 4), H, False),
 ("If the merchant's category is one of \"CRYPTO\", \"GAMBLING\", and the entry mode is online, hold it for the analysts as mule activity and keep checking the rest.", {"all": [L("event.merchant.category", "in", ["CRYPTO", "GAMBLING"]), L("event.entry_mode", "eq", "ONLINE")]}, H, False),
 ("If the customer's segment is \"STUDENT\" and the amount is at least 30000 Taka, hold it for the analysts as mule activity and keep checking the rest.", {"all": [L("event.customer.segment", "eq", "STUDENT"), L("event.amount", "gte", 30000)]}, H, False),
 ("If the payee was first paid 2 days ago or less, hold it for the analysts as mule activity, and keep checking the rest.", L("counterparty.first_seen_days", "lte", 2), H, False),
 ("If the total of transfers from this account to payees it had never paid before in the 90 minutes before this one is 100000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.", L("f.out_new_sum_90m", "gte", 100000), H, False),
 ("If the account is 30 days old or less, hold it for the analysts as mule activity, and keep checking the rest.", L("event.customer.account_age_days", "lte", 30), H, False),
 ("If the customer's last successful login was 5 minutes ago or less and the transfer rail is none of these: \"INTERNAL\", hold it for the analysts as mule activity and keep checking the rest.", {"all": [L("f.mins_since_login", "lte", 5), L("event.rail", "not_in", ["INTERNAL"])]}, H, False),
 ("If the largest MFS cash-out from this account in the 45 minutes before this one is 20000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.", L("f.cash_max_45m", "gte", 20000), H, False),
 ("If the number of different devices the customer logged in from in the 60 minutes before this event is 3 or more, decline it as an account takeover, freeze the account, and don't check any further rules.", L("f.devices_60m", "gte", 3), D, True),
 ("If the memo of the latest earlier transfer or MFS cash-out from this account contains any of these, ignoring case: \"urgent\", \"police\", hold it for the analysts as mule activity, and keep checking the rest.", L("f.last_out_memo", "contains_any", ["urgent", "police"]), H, False),
]
def norm(x):
    s = json.dumps(x, sort_keys=True, ensure_ascii=False)
    import re
    return re.sub(r'"undefined\.[^"]*"', '"undefined"', s)
ok = 0
for text, when, then, stop in C:
    try:
        g = parse_rule(text, regex_outcome); got = [g["when"], g["then"], g["stop"]]
    except Exception as e:
        got = "ERR " + repr(e)
    if norm(got) == norm([when, then, stop]):
        ok += 1
    else:
        print("MISS:", text[:110]); print("  want", norm(when)); print("  got ", got if isinstance(got, str) else norm(got[0]), "" if isinstance(got, str) else (got[1], got[2]))
print(f"{ok}/{len(C)}")
