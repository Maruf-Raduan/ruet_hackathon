"""Request validation: returns None if valid, else an error code (all 400)."""
import re
from datetime import datetime

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def valid_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def valid_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _req(obj, key):
    if key not in obj or obj[key] is None:
        raise Invalid("MISSING_FIELD")
    return obj[key]


def _str(obj, key):
    v = _req(obj, key)
    if not isinstance(v, str):
        raise Invalid("INVALID_FIELD")
    return v


def _int(obj, key, minimum=None):
    v = _req(obj, key)
    if not is_int(v) or (minimum is not None and v < minimum):
        raise Invalid("INVALID_FIELD")
    return v


def _enum(obj, key, allowed):
    v = _req(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise Invalid("INVALID_FIELD")
    return v


def _obj(obj, key):
    v = _req(obj, key)
    if not isinstance(v, dict):
        raise Invalid("INVALID_FIELD")
    return v


def _ts(obj, key):
    v = _req(obj, key)
    if not valid_ts(v):
        raise Invalid("INVALID_FIELD")
    return v


def _customer(ev):
    c = _obj(ev, "customer")
    _str(c, "id")
    _enum(c, "segment", SEGMENTS)
    _enum(c, "age_band", AGE_BANDS)
    _int(c, "account_age_days", 0)
    _int(c, "last_active_days", 0)
    _int(c, "avg_monthly_out", 0)
    _str(c, "home_geo")


def _memo(ev):
    if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
        raise Invalid("INVALID_FIELD")


def _ruleset(rs):
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    d = _obj(rs, "default")
    _req(d, "decision")
    _req(d, "reason")
    rules = _req(rs, "rules")
    if not isinstance(rules, list):
        raise Invalid("INVALID_FIELD")
    for r in rules:
        if not isinstance(r, dict):
            raise Invalid("INVALID_FIELD")
        _str(r, "id")
        _int(r, "priority")
        if not isinstance(_req(r, "enabled"), bool):
            raise Invalid("INVALID_FIELD")
        _str(r, "text")


def validate_envelope(ev):
    """Checks that don't need the session. Raises Invalid."""
    _str(ev, "session_id")
    _int(ev, "seq", 1)
    t = _req(ev, "type")
    _ts(ev, "ts")
    _ts(ev, "received_at")
    if not isinstance(t, str) or t not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    validate_fields(ev, t)


def validate_fields(ev, t):
    if t == "SESSION_START":
        cfg = _obj(ev, "config")
        _ts(cfg, "night_start")
        _ts(cfg, "night_end")
        _int(cfg, "hold_capacity_per_hour", 0)
        _int(cfg, "gap_timeout_ms", 0)
        accs = _req(cfg, "accounts")
        if not isinstance(accs, list):
            raise Invalid("INVALID_FIELD")
        for a in accs:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            _str(a, "account_id")
            _str(a, "customer_id")
            _int(a, "balance")
        _ruleset(_req(cfg, "rules"))
        return
    if t == "RULES_UPDATE":
        _ruleset(_req(ev, "rules"))
        return
    if t == "SESSION_END":
        return
    if t == "ANALYST_VERDICT":
        _int(ev, "ref_seq", 1)
        _enum(ev, "verdict", VERDICTS)
        return
    _customer(ev)
    if t in MONEY:
        _str(ev, "account_id")
        _int(ev, "amount", 1)
    if t == "TRANSFER":
        _enum(ev, "rail", RAILS)
        _str(ev, "device_id")
        _str(ev, "geo")
        cp = _obj(ev, "counterparty")
        _str(cp, "account_id")
        _str(cp, "bank")
        _str(cp, "name")
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        if cp["first_seen"] is not None and not valid_date(cp["first_seen"]):
            raise Invalid("INVALID_FIELD")
        _memo(ev)
    elif t == "MFS_CASHOUT":
        _str(ev, "agent_id")
        _str(ev, "geo")
        _memo(ev)
    elif t == "CARD_TXN":
        _str(ev, "card_id")
        m = _obj(ev, "merchant")
        _str(m, "id")
        _str(m, "category")
        _str(m, "country")
        _enum(ev, "entry_mode", ENTRY_MODES)
    elif t == "BILL_PAY":
        _str(ev, "biller_category")
    elif t == "SALARY_CREDIT":
        _str(ev, "source")
    elif t == "REMITTANCE_IN":
        _str(ev, "source_country")
    elif t == "LOGIN":
        _str(ev, "device_id")
        _str(ev, "geo")
        if not isinstance(_req(ev, "success"), bool):
            raise Invalid("INVALID_FIELD")
    elif t == "DEVICE_CHANGE":
        _str(ev, "old_device_id")
        _str(ev, "new_device_id")
    elif t == "PASSWORD_RESET":
        _str(ev, "device_id")
        _str(ev, "method")
    elif t == "BENEFICIARY_ADD":
        b = _obj(ev, "beneficiary")
        _str(b, "account_id")
        _str(b, "bank")
        _str(b, "name")
    # SIM_SWAP: customer only


def validate_accounts(ev, accounts):
    t = ev["type"]
    if t in MONEY:
        if ev["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
        if t == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
