"""Facts and features (rule_language.txt s1.5-s1.6 and keyword table s2). Pure stdlib."""
from datetime import datetime, timedelta, timezone

MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
_DHAKA = timezone(timedelta(hours=6))

BUILTINS = frozenset({
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def get_event_field(event, path):
    cur = event
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


_ts_cache = {}


def _ts(s):
    v = _ts_cache.get(s)
    if v is None:
        v = datetime.fromisoformat(s).astimezone(_DHAKA)
        if len(_ts_cache) > 200000:
            _ts_cache.clear()
        _ts_cache[s] = v
    return v


def _secs(ev):
    return _ts(ev["ts"])


def _tk(v):
    """Type-strict hashable key (True != 1, 1 != "1", 1 != 1.0)."""
    if isinstance(v, (dict, list)):
        import json
        return (type(v).__name__, json.dumps(v, sort_keys=True))
    return (type(v).__name__, v)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# kind: count | sum | max | distinct | latest_value | mins_since
# spec: (kind, types, key_path, window_min, include_current, arg, flt)
#   arg: value path for sum/max/distinct/latest_value
#   flt: optional predicate(event) -> bool
def _success_false(e):
    return e.get("success") is False


def _success_true(e):
    return e.get("success") is True


def _amt_big(e):
    a = e.get("amount")
    return _is_int(a) and a >= 10000


def _amt_small(e):
    a = e.get("amount")
    return _is_int(a) and a <= 100


def _new_payee(e):
    return get_event_field(e, "counterparty.first_seen") is None


_SPECS = {}


def _add(name, kind, types, key, window=None, inc=False, arg=None, flt=None):
    _SPECS[name] = (kind, frozenset(types), key, window, inc, arg, flt)


_add("f.agents_90m", "distinct", ["MFS_CASHOUT"], "account_id", 90, True, "agent_id")
_add("f.bills_20m", "count", ["BILL_PAY"], "account_id", 20)
_add("f.card_30m", "count", ["CARD_TXN"], "card_id", 30)
_add("f.card_cnt_5m", "count", ["CARD_TXN"], "card_id", 5)
_add("f.card_count_10m", "count", ["CARD_TXN"], "card_id", 10)
_add("f.card_max_120m", "max", ["CARD_TXN"], "card_id", 120, True, "amount")
_add("f.card_max_30m", "max", ["CARD_TXN"], "card_id", 30, False, "amount")
_add("f.card_txn_15m", "count", ["CARD_TXN"], "card_id", 15)
_add("f.cash_count_60m", "count", ["MFS_CASHOUT"], "customer.id", 60)
_add("f.cash_max_45m", "max", ["MFS_CASHOUT"], "account_id", 45, False, "amount")
_add("f.cashouts_10m", "count", ["MFS_CASHOUT"], "account_id", 10)
_add("f.cp_senders_30m", "distinct", ["TRANSFER"], "counterparty.account_id", 30, True, "account_id")
_add("f.cust_amt_60m", "sum", ["TRANSFER", "LOGIN"], "customer.id", 60, False, "amount")
_add("f.dev_big_60m", "count", ["TRANSFER", "MFS_CASHOUT"], "device_id", 60, False, None, _amt_big)
_add("f.dev_fail_30m", "count", ["LOGIN"], "device_id", 30, False, None, _success_false)
_add("f.dev_people_60m", "distinct", ["LOGIN", "TRANSFER"], "device_id", 60, False, "customer.id")
_add("f.devices_60m", "distinct", ["LOGIN"], "customer.id", 60, False, "device_id")
_add("f.failed_25m", "count", ["LOGIN"], "customer.id", 25, False, None, _success_false)
for _n in (20, 30, 45, 60):
    _add(f"f.failed_logins_{_n}m", "count", ["LOGIN"], "customer.id", _n, False, None, _success_false)
_add("f.last_memo", "latest_value", ["TRANSFER"], "account_id", arg="memo")
_add("f.last_out_memo", "latest_value", ["TRANSFER", "MFS_CASHOUT"], "account_id", arg="memo")
_add("f.last_reset_method", "latest_value", ["PASSWORD_RESET"], "customer.id", arg="method")
_add("f.mins_since_device_change", "mins_since", ["DEVICE_CHANGE"], "customer.id")
_add("f.mins_since_fail", "mins_since", ["LOGIN"], "customer.id", flt=_success_false)
_add("f.mins_since_login", "mins_since", ["LOGIN"], "customer.id", flt=_success_true)
_add("f.mins_since_out", "mins_since", _OUT, "account_id")
_add("f.mins_since_reset", "mins_since", ["PASSWORD_RESET"], "customer.id")
_add("f.mins_since_sim_swap", "mins_since", ["SIM_SWAP"], "customer.id")
_add("f.new_device", "latest_value", ["DEVICE_CHANGE"], "customer.id", arg="new_device_id")
_add("f.out_cnt_60m", "count", _OUT, "account_id", 60)
for _n in (10, 15, 20, 25, 30):
    _add(f"f.out_count_{_n}m", "count", _OUT, "account_id", _n)
_add("f.out_new_sum_90m", "sum", ["TRANSFER"], "account_id", 90, False, "amount", _new_payee)
_add("f.out_sum_30m_inc", "sum", _OUT, "account_id", 30, True, "amount")
for _n in (15, 30, 60, 90):
    _add(f"f.out_sum_{_n}m", "sum", _OUT, "account_id", _n, False, "amount")
_add("f.payers_60m", "distinct", ["TRANSFER"], "counterparty.account_id", 60, False, "account_id")
_add("f.senders_15m", "distinct", ["TRANSFER"], "counterparty.account_id", 15, True, "account_id")
_add("f.senders_to_cp_60m", "distinct", ["TRANSFER"], "counterparty.account_id", 60, True, "account_id")
_add("f.small_card_10m", "count", ["CARD_TXN"], "card_id", 10, False, None, _amt_small)
_add("f.tr_max_60m", "max", ["TRANSFER"], "account_id", 60, False, "amount")

KNOWN_FACTS = frozenset(BUILTINS | set(_SPECS))


def _qualifies(e, types, key, kv, flt):
    if e.get("type") not in types:
        return False
    v = get_event_field(e, key)
    if v is None or _tk(v) != kv:
        return False
    return flt is None or flt(e)


def _feature(name, event, history):
    kind, types, key, window, inc, arg, flt = _SPECS[name]
    cur_key = get_event_field(event, key)
    if cur_key is None:
        return None
    kv = _tk(cur_key)
    t = _secs(event)

    if kind in ("latest_value", "mins_since"):
        for e in reversed(history):
            if _qualifies(e, types, key, kv, flt):
                if kind == "mins_since":
                    return int((t - _secs(e)).total_seconds() // 60)
                return get_event_field(e, arg)
        return None

    lo = t - timedelta(minutes=window)
    pool = [e for e in history if _qualifies(e, types, key, kv, flt) and lo <= _secs(e) <= t]
    if inc and _qualifies(event, types, key, kv, flt):
        pool.append(event)

    if kind == "count":
        return len(pool)
    if kind == "distinct":
        return len({_tk(v) for v in (get_event_field(e, arg) for e in pool) if v is not None})
    vals = [get_event_field(e, arg) for e in pool]
    vals = [v for v in vals if _is_int(v)]
    if kind == "sum":
        return sum(vals)
    if kind == "max":
        return max(vals) if vals else None
    return None


def compute_fact(name, event, history, available_balance, confirmed_fraud):
    if not isinstance(name, str):
        return None
    if name.startswith("event."):
        return get_event_field(event, name[6:])
    if name in _SPECS:
        return _feature(name, event, history)
    if name not in BUILTINS:
        return None
    etype = event.get("type")
    if name == "account.balance":
        return available_balance if etype in MONEY_OUT else None
    if name.startswith("txn."):
        if etype not in MONEY_OUT:
            return None
        if name == "txn.hour":
            return _secs(event).hour
        if name == "txn.geo_is_home":
            geo = get_event_field(event, "geo")
            home = get_event_field(event, "customer.home_geo")
            if geo is None or home is None:
                return None
            return type(geo) is type(home) and geo == home
        amt = event.get("amount")
        avg = get_event_field(event, "customer.avg_monthly_out")
        if not _is_int(amt) or not _is_int(avg):
            return None
        return amt * 100 // max(1, avg)
    # counterparty.*
    if etype != "TRANSFER":
        return None
    if name == "counterparty.is_new":
        return get_event_field(event, "counterparty.first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = get_event_field(event, "counterparty.first_seen")
        if not isinstance(fs, str):
            return None
        try:
            d = datetime.fromisoformat(fs[:10]).date()
        except ValueError:
            return None
        return (_secs(event).date() - d).days
    cp = get_event_field(event, "counterparty.account_id")
    if name == "counterparty.confirmed_fraud":
        if cp is None:
            return None
        return cp in confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_event_field(event, "customer.id")
        if cp is None or cust is None:
            return None
        ck, pk = _tk(cust), _tk(cp)
        t = _secs(event)
        for e in reversed(history):
            if e.get("type") == "BENEFICIARY_ADD":
                c = get_event_field(e, "customer.id")
                b = get_event_field(e, "beneficiary.account_id")
                if c is not None and b is not None and _tk(c) == ck and _tk(b) == pk:
                    return int((t - _secs(e)).total_seconds() // 60)
        return None
    return None
