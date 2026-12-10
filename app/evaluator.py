"""Condition evaluation, fact collection and decision combining."""
import unicodedata

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "obj"
    return "other"


def _same(a, b):
    return _jtype(a) == _jtype(b) and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(v, op, value):
    if op == "is_missing":
        return v is None
    if v is None:
        return False
    if op == "eq":
        return _same(v, value)
    if op == "neq":
        return _jtype(v) == _jtype(value) and v != value
    if op in ("gt", "gte", "lt", "lte"):
        if _jtype(v) != "num" or _jtype(value) != "num":
            return False
        if op == "gt":
            return v > value
        if op == "gte":
            return v >= value
        if op == "lt":
            return v < value
        return v <= value
    if op == "in":
        if not isinstance(value, list):
            return False
        return any(_same(v, e) for e in value)
    if op == "not_in":
        if not isinstance(value, list):
            return False
        return not any(_same(v, e) for e in value)
    if op == "contains_any":
        if not isinstance(v, str) or not isinstance(value, list):
            return False
        nv = _norm(v)
        return any(isinstance(e, str) and _norm(e) in nv for e in value)
    return False


def evaluate(cond, get):
    """get(fact_name) -> value or None."""
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(evaluate(c, get) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, get) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], get)
    if "fact" in cond:
        return leaf(get(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


def facts_read(cond, out):
    """Collect fact names in condition order (dedup)."""
    if not isinstance(cond, dict):
        return out
    for k in ("all", "any"):
        if k in cond and isinstance(cond[k], list):
            for c in cond[k]:
                facts_read(c, out)
            return out
    if "not" in cond:
        return facts_read(cond["not"], out)
    f = cond.get("fact")
    if isinstance(f, str) and f not in out:
        out.append(f)
    return out


def combine(matched, default):
    """matched: compiled rules that matched, in evaluation order.
    Returns (decision, reason_codes).
    Organizer clarification (official): decision = strictest matched decision
    (DECLINE > HOLD > APPROVE); reason_codes = reasons ONLY of the matched rules whose
    decision equals that winning decision, in evaluation order, deduplicated; NONE is
    kept only when those winning rules give no other reason. matched_rules (built by the
    caller) still lists ALL matched rules."""
    if not matched:
        return default["decision"], [default["reason"]]
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY.get(d, 0))
    reasons = []
    for r in matched:
        if r["then"]["decision"] != decision:
            continue
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    return decision, reasons or ["NONE"]
