import json, os, sys
from datetime import datetime, timedelta
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.features import KNOWN_FACTS, compute_fact, get_event_field

BASE = datetime.fromisoformat("2026-12-10T23:00:00+06:00")


def ts(mins=0, secs=0):
    return (BASE + timedelta(minutes=mins, seconds=secs)).strftime("%Y-%m-%dT%H:%M:%S+06:00")


def ev(type_, at=0, secs=0, **kw):
    e = {"type": type_, "ts": ts(at, secs)}
    e.update(kw)
    return e


def cust(c="C1"):
    return {"id": c, "avg_monthly_out": 30000, "home_geo": "Dhaka"}


def out(type_="TRANSFER", at=0, secs=0, acct="A1", amount=100, **kw):
    return ev(type_, at, secs, account_id=acct, amount=amount, customer=cust(), **kw)


def login(at=0, secs=0, success=False, dev="D1", c="C1"):
    return ev("LOGIN", at, secs, customer=cust(c), device_id=dev, success=success)


def F(name, cur, hist=(), bal=0, cf=frozenset()):
    return compute_fact(name, cur, list(hist), bal, set(cf))


def boundary(name, mk_hist, cur, W, expect_in=1, expect_out=0):
    """event exactly W min before counts; W min + 1 s before does not."""
    assert F(name, cur, [mk_hist(-W)]) == expect_in
    assert F(name, cur, [mk_hist(-W, -1)]) == expect_out


def test_known_facts_expansion():
    assert "f.out_count_25m" in KNOWN_FACTS and "f.out_count_35m" not in KNOWN_FACTS
    assert "f.failed_logins_45m" in KNOWN_FACTS and "f.out_sum_90m" in KNOWN_FACTS
    assert "f.out_sum_45m" not in KNOWN_FACTS
    assert "event.type" not in KNOWN_FACTS and "txn.hour" in KNOWN_FACTS
    assert compute_fact("f.bogus", out(), [], 0, set()) is None
    assert compute_fact("f.out_count_35m", out(), [], 0, set()) is None
    assert compute_fact("risk.score", out(), [], 0, set()) is None


def test_event_field():
    e = {"a": {"b": 1, "n": None}, "arr": [1]}
    assert get_event_field(e, "a.b") == 1
    assert get_event_field(e, "a.n") is None
    assert get_event_field(e, "a.x.y") is None
    assert get_event_field(e, "arr.0") is None
    assert compute_fact("event.a.b", e, [], 0, set()) == 1


def test_agents_90m():
    cur = out("MFS_CASHOUT", agent_id="G9")
    h = lambda a, s=0: out("MFS_CASHOUT", a, s, agent_id="G1")
    assert F("f.agents_90m", cur, [h(-90)]) == 2
    assert F("f.agents_90m", cur, [h(-90, -1)]) == 1  # current counts
    assert F("f.agents_90m", out("TRANSFER"), [h(-10)]) == 1  # current does not qualify
    assert F("f.agents_90m", out("TRANSFER"), []) == 0
    assert F("f.agents_90m", ev("MFS_CASHOUT", agent_id="x"), []) is None  # no account_id
    # types differ
    hist = [out("MFS_CASHOUT", -5, agent_id=1), out("MFS_CASHOUT", -4, agent_id="1"),
            out("MFS_CASHOUT", -3, agent_id=True), out("MFS_CASHOUT", -2, agent_id=1)]
    assert F("f.agents_90m", out("MFS_CASHOUT", agent_id="z"), hist) == 4
    # other account ignored
    assert F("f.agents_90m", cur, [out("MFS_CASHOUT", -5, acct="A2", agent_id="q")]) == 1


def test_bills_20m():
    boundary("f.bills_20m", lambda m, s=0: out("BILL_PAY", m, s), out("BILL_PAY"), 20)
    assert F("f.bills_20m", out("BILL_PAY"), [out("BILL_PAY", -1, acct="A2")]) == 0
    assert F("f.bills_20m", ev("BILL_PAY"), []) is None
    assert F("f.bills_20m", out("BILL_PAY"), [out("TRANSFER", -1)]) == 0


def card(at=0, secs=0, cid="K1", amount=100):
    return ev("CARD_TXN", at, secs, account_id="A1", card_id=cid, amount=amount, customer=cust())


@pytest.mark.parametrize("name,W", [("f.card_30m", 30), ("f.card_cnt_5m", 5),
                                    ("f.card_count_10m", 10), ("f.card_txn_15m", 15)])
def test_card_counts(name, W):
    boundary(name, lambda m, s=0: card(m, s), card(), W)
    assert F(name, card(), [card(-1, cid="K2")]) == 0
    assert F(name, ev("CARD_TXN"), [card(-1)]) is None


def test_card_max():
    assert F("f.card_max_120m", card(amount=5), [card(-120, amount=900)]) == 900
    assert F("f.card_max_120m", card(amount=5), [card(-120, -1, amount=900)]) == 5  # current counts
    assert F("f.card_max_120m", card(amount=5), [card(-1, amount=3)]) == 5
    assert F("f.card_max_120m", out("TRANSFER", card_id="K1"), []) is None
    assert F("f.card_max_30m", card(amount=5), [card(-30, amount=900)]) == 900
    assert F("f.card_max_30m", card(amount=5), [card(-30, -1, amount=900)]) is None
    assert F("f.card_max_30m", card(amount=5), [card(-1, amount=7), card(-2, amount=9)]) == 9
    assert F("f.card_max_30m", ev("CARD_TXN", amount=1), [card(-1)]) is None


def test_cash_count_60m_by_customer():
    cur = out("MFS_CASHOUT")
    boundary("f.cash_count_60m", lambda m, s=0: out("MFS_CASHOUT", m, s, acct="A2"), cur, 60)
    other = out("MFS_CASHOUT", -1)
    other["customer"] = cust("C2")
    assert F("f.cash_count_60m", cur, [other]) == 0
    assert F("f.cash_count_60m", ev("MFS_CASHOUT", account_id="A1"), [other]) is None


def test_cash_max_45m():
    cur = out("MFS_CASHOUT", amount=1)
    assert F("f.cash_max_45m", cur, [out("MFS_CASHOUT", -45, amount=77)]) == 77
    assert F("f.cash_max_45m", cur, [out("MFS_CASHOUT", -45, -1, amount=77)]) is None
    assert F("f.cash_max_45m", cur, [out("TRANSFER", -5, amount=77)]) is None


def test_cashouts_10m():
    boundary("f.cashouts_10m", lambda m, s=0: out("MFS_CASHOUT", m, s), out("MFS_CASHOUT"), 10)
    assert F("f.cashouts_10m", ev("MFS_CASHOUT"), []) is None


def tr(at=0, secs=0, acct="A1", cp="P1", amount=100, **kw):
    return ev("TRANSFER", at, secs, account_id=acct, amount=amount, customer=cust(),
              counterparty={"account_id": cp, "first_seen": None}, **kw)


def test_cp_senders_30m():
    cur = tr(acct="A9")
    assert F("f.cp_senders_30m", cur, [tr(-30, acct="A1")]) == 2
    assert F("f.cp_senders_30m", cur, [tr(-30, -1, acct="A1")]) == 1
    assert F("f.cp_senders_30m", cur, [tr(-5, acct="A1", cp="P2")]) == 1
    assert F("f.cp_senders_30m", cur, [tr(-5, acct="A1"), tr(-6, acct="A1")]) == 2
    assert F("f.cp_senders_30m", out("MFS_CASHOUT"), []) is None
    assert F("f.cp_senders_30m", out("MFS_CASHOUT", counterparty={"account_id": "P1"}), []) == 0


def test_cust_amt_60m():
    cur = tr()
    assert F("f.cust_amt_60m", cur, [tr(-60, amount=40)]) == 40
    assert F("f.cust_amt_60m", cur, [tr(-60, -1, amount=40)]) == 0
    assert F("f.cust_amt_60m", cur, [login(-5), tr(-3, amount=7), out("MFS_CASHOUT", -2, amount=500)]) == 7
    assert F("f.cust_amt_60m", ev("TRANSFER"), [tr(-3)]) is None


def test_dev_big_60m():
    cur = tr(device_id="D1")
    big = lambda m, s=0, a=10000: tr(m, s, amount=a, device_id="D1")
    assert F("f.dev_big_60m", cur, [big(-60)]) == 1
    assert F("f.dev_big_60m", cur, [big(-60, -1)]) == 0
    assert F("f.dev_big_60m", cur, [big(-1, a=9999)]) == 0
    assert F("f.dev_big_60m", cur, [out("MFS_CASHOUT", -1, amount=20000, device_id="D1")]) == 1
    assert F("f.dev_big_60m", cur, [tr(-1, amount=20000, device_id="D2")]) == 0
    assert F("f.dev_big_60m", tr(), [big(-1)]) is None


def test_dev_fail_30m():
    cur = login(success=True)
    boundary("f.dev_fail_30m", lambda m, s=0: login(m, s, success=False), cur, 30)
    assert F("f.dev_fail_30m", cur, [login(-1, success=True)]) == 0
    assert F("f.dev_fail_30m", cur, [login(-1, dev="D2")]) == 0
    assert F("f.dev_fail_30m", ev("LOGIN", success=False), [login(-1)]) is None


def test_dev_people_60m():
    cur = login(c="C1", dev="D1")
    h = lambda m, s=0, c="C2": login(m, s, c=c, dev="D1")
    assert F("f.dev_people_60m", cur, [h(-60)]) == 1
    assert F("f.dev_people_60m", cur, [h(-60, -1)]) == 0
    assert F("f.dev_people_60m", cur, [h(-5, c="C2"), h(-4, c="C3"), tr(-3, device_id="D1")]) == 3  # C1 from transfer
    assert F("f.dev_people_60m", cur, [h(-5, c=5), h(-4, c="5")]) == 2
    assert F("f.dev_people_60m", ev("LOGIN", customer=cust()), []) is None


def test_devices_60m():
    cur = login(dev="D9", c="C1")
    h = lambda m, s=0, d="D1": login(m, s, dev=d)
    assert F("f.devices_60m", cur, [h(-60)]) == 1
    assert F("f.devices_60m", cur, [h(-60, -1)]) == 0
    assert F("f.devices_60m", cur, [h(-5, d="D1"), h(-4, d="D1"), h(-3, d="D2"), h(-2, d=1), h(-1, d=True)]) == 4
    assert F("f.devices_60m", ev("LOGIN"), []) is None


def test_failed_family():
    for name, W in [("f.failed_25m", 25), ("f.failed_logins_20m", 20), ("f.failed_logins_30m", 30),
                    ("f.failed_logins_45m", 45), ("f.failed_logins_60m", 60)]:
        cur = login(success=True)
        boundary(name, lambda m, s=0: login(m, s, success=False), cur, W)
        assert F(name, cur, [login(-1, success=True)]) == 0
        assert F(name, cur, [login(-1, c="C2")]) == 0
        assert F(name, ev("LOGIN"), [login(-1)]) is None
        # success missing / non-bool does not count
        bad = login(-1)
        del bad["success"]
        assert F(name, cur, [bad]) == 0
        bad["success"] = 0
        assert F(name, cur, [bad]) == 0


def test_last_values():
    cur = tr()
    assert F("f.last_memo", cur, []) is None
    assert F("f.last_memo", cur, [tr(-50, memo="old"), tr(-1, memo="new")]) == "new"
    assert F("f.last_memo", cur, [tr(-50, memo="old"), tr(-1)]) is None  # latest lacks memo
    assert F("f.last_memo", cur, [tr(-50, memo="old"), tr(-1, memo=None)]) is None
    assert F("f.last_memo", cur, [tr(-1, memo="t"), out("MFS_CASHOUT", -1, memo="m")]) == "t"
    assert F("f.last_memo", cur, [tr(-1, acct="A2", memo="t")]) is None
    assert F("f.last_memo", ev("TRANSFER"), [tr(-1, memo="t")]) is None
    assert F("f.last_out_memo", cur, [tr(-5, memo="t"), out("MFS_CASHOUT", -1, memo="m")]) == "m"
    assert F("f.last_out_memo", cur, [tr(-5, memo="t"), out("MFS_CASHOUT", -1)]) is None
    assert F("f.last_out_memo", cur, [out("CARD_TXN", -1, memo="c")]) is None
    r = lambda m, **kw: ev("PASSWORD_RESET", m, customer=cust(), **kw)
    assert F("f.last_reset_method", cur, [r(-9, method="SMS_OTP"), r(-3, method="CALL_CENTER")]) == "CALL_CENTER"
    assert F("f.last_reset_method", cur, [r(-9, method="SMS_OTP"), r(-3)]) is None
    assert F("f.last_reset_method", cur, []) is None
    dc = lambda m, **kw: ev("DEVICE_CHANGE", m, customer=cust(), **kw)
    assert F("f.new_device", cur, [dc(-9, new_device_id="D1"), dc(-3, new_device_id="D2")]) == "D2"
    assert F("f.new_device", cur, [dc(-9, new_device_id="D1"), dc(-3)]) is None
    assert F("f.new_device", cur, []) is None


def test_mins_since_family():
    cur = tr()
    sw = lambda m, s=0: ev("SIM_SWAP", m, s, customer=cust())
    assert F("f.mins_since_sim_swap", cur, [sw(-15)]) == 15
    assert F("f.mins_since_sim_swap", cur, [sw(-15, -59)]) == 15
    assert F("f.mins_since_sim_swap", cur, [sw(-16)]) == 16
    assert F("f.mins_since_sim_swap", cur, [sw(0)]) == 0
    assert F("f.mins_since_sim_swap", cur, [sw(-30), sw(-5)]) == 5
    assert F("f.mins_since_sim_swap", cur, []) is None
    assert F("f.mins_since_sim_swap", ev("TRANSFER"), [sw(-5)]) is None
    pr = lambda m, s=0: ev("PASSWORD_RESET", m, s, customer=cust())
    assert F("f.mins_since_reset", cur, [pr(-7, -30)]) == 7
    dcg = lambda m: ev("DEVICE_CHANGE", m, customer=cust())
    assert F("f.mins_since_device_change", cur, [dcg(-4)]) == 4
    assert F("f.mins_since_device_change", cur, [sw(-4)]) is None
    assert F("f.mins_since_fail", cur, [login(-9, success=False), login(-2, success=True)]) == 9
    assert F("f.mins_since_login", cur, [login(-9, success=False), login(-2, success=True)]) == 2
    assert F("f.mins_since_login", cur, [login(-9, success=False)]) is None
    assert F("f.mins_since_out", cur, [out("BILL_PAY", -3, -10), tr(-30, acct="A2")]) == 3
    assert F("f.mins_since_out", cur, [out("SALARY_CREDIT", -3)]) is None
    assert F("f.mins_since_out", ev("TRANSFER"), [out("BILL_PAY", -3)]) is None


def test_out_counts():
    for name, W in [("f.out_cnt_60m", 60), ("f.out_count_10m", 10), ("f.out_count_15m", 15),
                    ("f.out_count_20m", 20), ("f.out_count_25m", 25), ("f.out_count_30m", 30)]:
        for t in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"):
            boundary(name, lambda m, s=0: out(t, m, s), tr(), W)
        assert F(name, tr(), [out("SALARY_CREDIT", -1), login(-1)]) == 0
        assert F(name, tr(), [out("TRANSFER", -1, acct="A2")]) == 0
        assert F(name, ev("TRANSFER"), []) is None
        assert F(name, tr(), []) == 0


def test_out_new_sum_90m():
    cur = tr()
    new = lambda m, s=0, a=50: tr(m, s, amount=a)
    assert F("f.out_new_sum_90m", cur, [new(-90)]) == 50
    assert F("f.out_new_sum_90m", cur, [new(-90, -1)]) == 0
    old = tr(-5, amount=70)
    old["counterparty"]["first_seen"] = "2026-12-01"
    assert F("f.out_new_sum_90m", cur, [old, new(-4, a=3)]) == 3
    nocp = ev("TRANSFER", -3, account_id="A1", amount=9)
    assert F("f.out_new_sum_90m", cur, [nocp]) == 9  # first_seen missing counts
    assert F("f.out_new_sum_90m", cur, [out("MFS_CASHOUT", -3)]) == 0


def test_out_sums():
    for name, W in [("f.out_sum_15m", 15), ("f.out_sum_30m", 30), ("f.out_sum_60m", 60), ("f.out_sum_90m", 90)]:
        cur = tr(amount=1000)
        assert F(name, cur, [out("CARD_TXN", -W, amount=40)]) == 40
        assert F(name, cur, [out("CARD_TXN", -W, -1, amount=40)]) == 0
        assert F(name, cur, [out("BILL_PAY", -1, amount=5), out("TRANSFER", -2, amount=6)]) == 11
        assert F(name, cur, [out("TRANSFER", -1, acct="A2", amount=6)]) == 0
        no_amt = ev("TRANSFER", -1, account_id="A1")
        assert F(name, cur, [no_amt, out("TRANSFER", -2, amount=6)]) == 6
        assert F(name, ev("TRANSFER", amount=1), []) is None
    cur = tr(amount=1000)
    assert F("f.out_sum_30m_inc", cur, [out("CARD_TXN", -30, amount=40)]) == 1040
    assert F("f.out_sum_30m_inc", cur, [out("CARD_TXN", -30, -1, amount=40)]) == 1000
    assert F("f.out_sum_30m_inc", ev("SALARY_CREDIT", account_id="A1", amount=5), [out("CARD_TXN", -1, amount=40)]) == 40


def test_payers_senders():
    cur = tr(acct="A9")
    h = lambda m, s=0, a="A1": tr(m, s, acct=a)
    assert F("f.payers_60m", cur, [h(-60)]) == 1
    assert F("f.payers_60m", cur, [h(-60, -1)]) == 0
    assert F("f.payers_60m", cur, [h(-5, a="A1"), h(-6, a="A1"), h(-7, a="A2")]) == 2
    assert F("f.senders_15m", cur, [h(-15)]) == 2
    assert F("f.senders_15m", cur, [h(-15, -1)]) == 1
    assert F("f.senders_15m", cur, [h(-1, a="A9")]) == 1  # same account as current: distinct
    assert F("f.senders_to_cp_60m", cur, [h(-60)]) == 2
    assert F("f.senders_to_cp_60m", cur, [h(-60, -1)]) == 1
    assert F("f.senders_to_cp_60m", out("MFS_CASHOUT"), []) is None
    assert F("f.senders_15m", tr(), [tr(-1, cp="P2")]) == 1


def test_small_card_10m():
    boundary("f.small_card_10m", lambda m, s=0: card(m, s, amount=100), card(), 10)
    assert F("f.small_card_10m", card(), [card(-1, amount=101)]) == 0
    assert F("f.small_card_10m", card(), [card(-1, amount=0)]) == 1
    assert F("f.small_card_10m", card(), [card(-1, amount=True)]) == 0


def test_tr_max_60m():
    cur = tr()
    assert F("f.tr_max_60m", cur, [tr(-60, amount=80)]) == 80
    assert F("f.tr_max_60m", cur, [tr(-60, -1, amount=80)]) is None
    assert F("f.tr_max_60m", cur, [tr(-5, amount=3), tr(-6, amount=9)]) == 9
    assert F("f.tr_max_60m", cur, [out("CARD_TXN", -5, amount=9)]) is None
    assert F("f.tr_max_60m", ev("TRANSFER"), [tr(-5)]) is None


def test_builtins():
    t = tr(amount=45000)
    t["customer"]["avg_monthly_out"] = 30000
    assert F("account.balance", t, bal=777) == 777
    assert F("txn.hour", t) == 23
    assert F("txn.hour", ev("MFS_CASHOUT", 60, account_id="A1")) == 0
    assert F("txn.hour", ev("LOGIN")) is None
    assert F("txn.amount_pct_of_monthly_avg", t) == 150
    t["amount"] = 1
    assert F("txn.amount_pct_of_monthly_avg", t) == 0
    t["customer"]["avg_monthly_out"] = 0
    t["amount"] = 7
    assert F("txn.amount_pct_of_monthly_avg", t) == 700
    # geo
    g = out("MFS_CASHOUT", geo="Dhaka")
    assert F("txn.geo_is_home", g) is True
    g["geo"] = "dhaka"
    assert F("txn.geo_is_home", g) is False
    assert F("txn.geo_is_home", out("CARD_TXN")) is None
    # counterparty
    assert F("counterparty.is_new", tr()) is True
    seen = tr()
    seen["counterparty"]["first_seen"] = "2026-12-08"
    assert F("counterparty.is_new", seen) is False
    assert F("counterparty.first_seen_days", seen) == 2
    seen["counterparty"]["first_seen"] = "2026-12-10"
    assert F("counterparty.first_seen_days", seen) == 0
    late = ev("TRANSFER", 90, account_id="A1", counterparty={"account_id": "P1", "first_seen": "2026-12-10"})
    assert F("counterparty.first_seen_days", late) == 1  # Dhaka date 12-11 at 00:30
    assert F("counterparty.first_seen_days", tr()) is None
    assert F("counterparty.is_new", out("MFS_CASHOUT")) is None
    assert F("counterparty.confirmed_fraud", tr(), cf={"P1"}) is True
    assert F("counterparty.confirmed_fraud", tr(), cf={"P2"}) is False
    assert F("counterparty.confirmed_fraud", out("CARD_TXN"), cf={"P1"}) is None
    # beneficiary add
    ba = lambda m, s=0, p="P1", c="C1": ev("BENEFICIARY_ADD", m, s, customer=cust(c), beneficiary={"account_id": p})
    assert F("counterparty.mins_since_beneficiary_add", tr(), [ba(-5, -30)]) == 5
    assert F("counterparty.mins_since_beneficiary_add", tr(), [ba(-9), ba(-2)]) == 2
    assert F("counterparty.mins_since_beneficiary_add", tr(), [ba(-9), ba(-2, p="P2")]) == 9
    assert F("counterparty.mins_since_beneficiary_add", tr(), [ba(-2, c="C2")]) is None
    assert F("counterparty.mins_since_beneficiary_add", tr(), []) is None
    assert F("counterparty.mins_since_beneficiary_add", out("MFS_CASHOUT"), [ba(-2)]) is None
    assert isinstance(F("txn.hour", t), int)


def test_night0():
    path = os.path.join(os.path.dirname(__file__), "..", "docs", "Night_Watch_Night_0.json")
    with open(path, encoding="utf-8") as f:
        dl = json.load(f)["deliveries"]
    evs = {d["event"]["seq"]: d["event"] for d in dl}
    hist = [evs[i] for i in range(1, 6)]
    cur = evs[6]
    assert F("f.mins_since_sim_swap", cur, hist) == 15
    assert F("counterparty.is_new", cur, hist) is True
    assert F("f.out_count_10m", cur, hist) == 0
    assert F("f.failed_logins_45m", cur, hist) == 2
