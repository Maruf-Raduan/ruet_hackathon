"""Compile paraphrased rule texts with the live LLM and compare with expected JSON.
Usage: GEMINI_API_KEY=... python tests/compile_check.py   (uses the cache; set NO_CACHE=1 to bypass)"""
import asyncio, json, os, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app import compiler as C

def L(f, o, v=None): return {"fact": f, "op": o, "value": v}
def T(d, r="NONE", fr=False): return {"decision": d, "reason": r, "freeze": fr}

CASES = [
 ("If the transfer is sent by RTGS and the amount is more than 1000000 Taka, hold it for the analysts as mule activity, and keep checking the rest.",
  {"all": [L("event.rail","eq","RTGS"), L("event.amount","gt",1000000)]}, T("HOLD","MULE_ACTIVITY"), False),
 ("Decline it as card testing and don't check any further rules when the number of earlier card payments on the same card in the 5 minutes before this one is 3 or more.",
  L("f.card_cnt_5m","gte",3), T("DECLINE","CARD_TESTING"), True),
 ("Approve it with no fraud reason, and keep checking the rest, when the customer is an elderly customer.",
  L("event.customer.segment","eq","ELDERLY"), T("APPROVE"), False),
 ("When the customer is aged 60 or more and it's a transfer to a payee they have never paid before, decline it as a social engineering scam, freeze the account, and don't check any further rules.",
  {"all": [L("event.customer.age_band","eq","60+"), L("counterparty.is_new","eq",True)]}, T("DECLINE","SOCIAL_ENGINEERING_SCAM",True), True),
 ("If the hour in Dhaka is less than 5, hold it for the analysts as an account takeover and keep checking the rest.",
  L("txn.hour","lt",5), T("HOLD","ACCOUNT_TAKEOVER"), False),
 ("If whether the payee is new equals the number 1, decline it with no fraud reason and keep checking the rest.",
  L("counterparty.is_new","eq",1), T("DECLINE"), False),
 ("If the memo is equal to the string \"7000\", hold it for the analysts as mule activity, and keep checking the rest.",
  L("event.memo","eq","7000"), T("HOLD","MULE_ACTIVITY"), False),
 ("Hold it for the analysts as a social engineering scam and keep checking the rest if the memo contains any of these, ignoring case: \"gift\", \"lottery\", \"জরুরি\".",
  L("event.memo","contains_any",["gift","lottery","জরুরি"]), T("HOLD","SOCIAL_ENGINEERING_SCAM"), False),
 ("If the memo is missing or null, approve it with no fraud reason, and don't check any further rules.",
  L("event.memo","is_missing"), T("APPROVE"), True),
 ("If the merchant's country is none of these: \"BD\", then hold it for the analysts as card testing, and keep checking the rest.",
  L("event.merchant.country","not_in",["BD"]), T("HOLD","CARD_TESTING"), False),
 ("If the transfer rail is one of NPSB, BEFTN, decline it as mule activity and keep checking the rest.",
  L("event.rail","in",["NPSB","BEFTN"]), T("DECLINE","MULE_ACTIVITY"), False),
 ("If the rail is one of an empty list of values, which is never true, approve it with no fraud reason and keep checking the rest.",
  L("event.rail","in",[]), T("APPROVE"), False),
 ("If the merchant category is none of an empty list of values, which is always true, hold it for the analysts as card testing and keep checking the rest.",
  L("event.merchant.category","not_in",[]), T("HOLD","CARD_TESTING"), False),
 ("When all of an empty list of conditions are met, which is always true, approve it with no fraud reason and don't check any further rules.",
  {"all": []}, T("APPROVE"), True),
 ("It is not the case that both the customer's latest SIM swap was 30 minutes ago or less and the amount is at least 5000 Taka. If so, hold it for the analysts as an account takeover, and keep checking the rest.",
  {"not": {"all": [L("f.mins_since_sim_swap","lte",30), L("event.amount","gte",5000)]}}, T("HOLD","ACCOUNT_TAKEOVER"), False),
 ("Decline it as mule activity and keep checking the rest when the payee name is not equal to \"Rahim Uddin\".",
  L("event.counterparty.name","neq","Rahim Uddin"), T("DECLINE","MULE_ACTIVITY"), False),
 ("If the customer's account balance is something other than -5, hold it for the analysts with no fraud reason, and keep checking the rest.",
  L("account.balance","neq",-5), T("HOLD"), False),
 ("If either the amount is no more than 100 Taka or the amount as a percent of the customer's average monthly outgoing amount is 500 or more, hold it for the analysts as card testing, and keep checking the rest.",
  {"any": [L("event.amount","lte",100), L("txn.amount_pct_of_monthly_avg","gte",500)]}, T("HOLD","CARD_TESTING"), False),
 ("If the payee was last added as a beneficiary 10 minutes ago or less, and the payee is confirmed as a fraudster, decline it as mule activity, freeze the account, and don't check any further rules.",
  {"all": [L("counterparty.mins_since_beneficiary_add","lte",10), L("counterparty.confirmed_fraud","eq",True)]}, T("DECLINE","MULE_ACTIVITY",True), True),
 ("Hold it for the analysts as an account takeover, and keep checking the rest, if the customer's risk score is more than 80.",
  L("undefined.risk_score","gt",80), T("HOLD","ACCOUNT_TAKEOVER"), False),
 ("If the customer failed to log in 3 or more times in the 15 minutes before this event, decline it as an account takeover and keep checking the rest.",
  L("undefined.failed_logins_15m","gte",3), T("DECLINE","ACCOUNT_TAKEOVER"), False),
 ("If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this account in the 30 minutes before this one, counting this one too, is more than 100000 Taka, hold it for the analysts as mule activity and keep checking the rest.",
  L("f.out_sum_30m_inc","gt",100000), T("HOLD","MULE_ACTIVITY"), False),
 ("If the number of different MFS agents used for this account's MFS cash-outs in the 90 minutes before this event, counting this one, is 3 or more, decline it as mule activity, and don't check any further rules.",
  L("f.agents_90m","gte",3), T("DECLINE","MULE_ACTIVITY"), True),
 ("If the customer's latest password reset method is equal to \"CALL_CENTER\" and the password was reset 120 minutes ago or less, decline it as an account takeover and freeze the account. Keep checking the rest.",
  {"all": [L("f.last_reset_method","eq","CALL_CENTER"), L("f.mins_since_reset","lte",120)]}, T("DECLINE","ACCOUNT_TAKEOVER",True), False),
 ("If both the entry mode is online and either the merchant category is \"GAMBLING\" or the number of earlier card payments on the same card in the 10 minutes before this one is 4 or more, hold it for the analysts as card testing, and keep checking the rest.",
  {"all": [L("event.entry_mode","eq","ONLINE"), {"any": [L("event.merchant.category","eq","GAMBLING"), L("f.card_count_10m","gte",4)]}]}, T("HOLD","CARD_TESTING"), False),
]

async def main():
    if os.environ.get("NO_CACHE"): C._cache.clear()
    if not os.environ.get("GEMINI_API_KEY"):
        print("GEMINI_API_KEY not set"); return
    ok = 0
    rs = {"version": "t", "default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": f"C{i:02d}", "priority": i, "enabled": True, "text": c[0]} for i, c in enumerate(CASES)]}
    t0 = time.monotonic()
    try:
        out = await C.compile_ruleset(rs)
    except C.CompilationError as e:
        print("BATCH FAILED", e, "in %.2fs" % (time.monotonic() - t0)); out = None
    print("whole ruleset of %d rules: %.2fs" % (len(CASES), time.monotonic() - t0))
    if out is None:  # compile singly
        out = []
        for r in rs["rules"]:
            try: out.append((await C.compile_ruleset({**rs, "rules": [r]}))[0])
            except C.CompilationError as e: out.append(None)
    for (text, when, then, stop), o in zip(CASES, out):
        good = o is not None and o["when"] == when and o["then"] == then and o["stop"] == stop
        ok += good
        if not good:
            print("MISMATCH:", text[:90]); print("  want", json.dumps([when, then, stop], ensure_ascii=False)); print("  got ", json.dumps(o and [o["when"], o["then"], o["stop"]], ensure_ascii=False))
    print(f"{ok}/{len(CASES)} exact")

asyncio.run(main())
