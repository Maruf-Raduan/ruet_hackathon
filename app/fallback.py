"""Deterministic English -> condition parser. Used ONLY when every Gemini attempt failed.

parse_rule(text) -> {"when": cond, "then": {...}, "stop": bool}; raises ValueError if the
structure cannot be parsed. Unknown subjects become "undefined.*" facts (evaluate as missing).
Outcome/stop/freeze come from compiler.regex_outcome (fixed words, spec §1.7)."""
from __future__ import annotations

import re
import unicodedata

# ---------------------------------------------------------------- outcome
_OUTCOME_RES = [
    r"(?:and\s+)?(?:then\s+)?(?:approve|hold|decline)\s+it(?:\s+for\s+(?:the\s+)?analysts?(?:\s+to\s+review)?)?",
    r"as\s+(?:an?\s+)?(?:account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|dormant\s+reactivation)",
    r"with\s+no\s+fraud\s+reason",
    r"(?:and\s+)?freeze\s+the\s+account",
    r"(?:and\s+)?(?:do\s+not|don't|dont)\s+check\s+any\s+further\s+rules",
    r"(?:and\s+)?keep\s+checking\s+the\s+rest",
    r"once\s+(?:that|this|it)\s+matches,?",
    r"(?:and\s+)?if\s+(?:so|that\s+(?:matches|happens)),?",
    r"(?:and\s+)?(?:when|if)\s+(?:that|this|it)\s+(?:matches|happens),?",
]
_OUTCOME_RE = re.compile("|".join(f"(?:{r})" for r in _OUTCOME_RES), re.I)

SEGMENTS = {"student": "STUDENT", "students": "STUDENT", "salaried": "SALARIED",
            "business": "BUSINESS", "elderly": "ELDERLY", "expat family": "EXPAT_FAMILY",
            "expat_family": "EXPAT_FAMILY", "expat-family": "EXPAT_FAMILY", "general": "GENERAL"}
RAILS = ["NPSB", "BEFTN", "RTGS", "INTERNAL"]
TYPES = [("mfs cash-out", "MFS_CASHOUT"), ("cash-out", "MFS_CASHOUT"), ("cash out", "MFS_CASHOUT"),
         ("card payment", "CARD_TXN"), ("bill payment", "BILL_PAY"), ("transfer", "TRANSFER"),
         ("salary credit", "SALARY_CREDIT"), ("incoming remittance", "REMITTANCE_IN")]


def _norm(t):
    t = unicodedata.normalize("NFC", t)
    return t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')


# ---------------------------------------------------------------- tokenising
class P:
    """Protects quoted strings as placeholders QSn."""

    def __init__(self, text):
        self.q = []

        def rep(m):
            self.q.append(m.group(1))
            return f" QS{len(self.q) - 1} "
        self.text = re.sub(r'"([^"]*)"', rep, text)


def _condition_text(t):
    t = _OUTCOME_RE.sub(" \x00 ", t)
    parts = [p for p in re.split(r"\x00|(?<=[a-z0-9\)])\.\s", t)]
    def clean(p):
        p = p.strip(" ,.;:")
        p = re.sub(r"^(?:then|and|so|,)\s+", "", p, flags=re.I).strip(" ,.;:")
        p = re.sub(r"\s+(?:then|and)$", "", p, flags=re.I).strip(" ,.;:")
        return p
    parts = [clean(p) for p in parts]
    parts = [p for p in parts if len(p.split()) >= 2 or re.search(r"QS\d", p)]
    if not parts:
        raise ValueError("no condition text")
    c = max(parts, key=len)
    c = re.sub(r"^(?:if|when|whenever|where)\s+", "", c, flags=re.I)
    c = re.sub(r"^(?:it\s+is\s+)?(?:the\s+)?case\s+that\s+", "", c, flags=re.I) if c.lower().startswith("case that") else c
    return c.strip(" ,.;:")


_ENUMS = [
    (r"\(?\s*(?:an?\s+)?transfers?,\s*(?:an?\s+)?mfs\s+cash-?outs?,\s*(?:an?\s+)?card\s+payments?,?\s+(?:or|and)\s+(?:an?\s+)?bill\s+payments?\s*\)?", " OUTPAY "),
    (r"\(?\s*(?:an?\s+)?transfers?\s+or\s+(?:an?\s+)?mfs\s+cash-?outs?\s*\)?", " TRORCASH "),
    (r"\(?\s*(?:an?\s+)?logins?\s+or\s+(?:an?\s+)?transfers?\s*\)?", " LOGORTR "),
    (r"\(?\s*(?:an?\s+)?transfers?\s+or\s+(?:an?\s+)?logins?\s*\)?", " TRORLOG "),
]


_PROTECT = [
    (r",?\s*which\s+is\s+(?:never|always)\s+true,?", " "),
    (r",?\s*(counting|including|plus)\s+(this\s+(?:one|event|payment|transfer|cash-?out))(\s+too|\s+as\s+well|\s+itself)?\s*,?",
     lambda m: " " + "~".join((m.group(1) + " " + m.group(2) + (m.group(3) or "")).split()) + " "),
    (r"\bor\s+(more|less|fewer|older|earlier|over|above|greater)\b", r"or~\1"),
    (r"\bmissing\s+or\s+null\b", "missing~or~null"),
    (r",?\s*ignoring\s+case\s*,?\s*:?", " ignoring~case: "),
]


def _tokens(s):
    for rx, rep in _ENUMS:
        s = re.sub(rx, rep, s, flags=re.I)
    for rx, rep in _PROTECT:
        s = re.sub(rx, rep, s, flags=re.I)
    s = re.sub(r"([,;:])", r" \1 ", s)
    return s.split()


LIST_INTRO = re.compile(r"^(?:all|any\s+one|any|each|every)\s+of\s+these$|^(?:\w+)\s+things(?:\s+\w+)*$", re.I)


class Parser:
    def __init__(self, toks):
        self.t = toks
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j].lower() if j < len(self.t) else None

    def at(self, *words):
        return all(self.peek(k) == w for k, w in enumerate(words))

    def take(self, *words):
        if self.at(*words):
            self.i += len(words)
            return True
        return False

    # expr := item ( (","? ("and"|"or") | ",") item )*   (mixed and/or at top level -> error)
    def expr(self, stop=()):
        items = [self.item(stop)]
        joiner = None
        while self.i < len(self.t) and self.peek() not in stop:
            save = self.i
            self.take(",")
            j = None
            if self.take("and"):
                j = "all"
            elif self.take("or"):
                j = "any"
            elif self.t[save] == ",":
                j = joiner or "all"
            else:
                self.i = save
                break
            self.take("also")
            if joiner and j != joiner:
                raise ValueError("mixed and/or")
            joiner = j
            items.append(self.item(stop))
        if len(items) == 1:
            return items[0]
        return {joiner: items}

    def item(self, stop=()):
        # prefixes that add no meaning
        while True:
            if self.take("on", "top", "of"):
                while self.peek() in ("both", "all", "of", "those", "that", "these", "them", "this", ","):
                    self.i += 1
                continue
            if self.peek() in ("also", "then"):
                self.i += 1
                continue
            break
        if self.take("it", "is", "not", "the", "case", "that") or self.take("it's", "not", "the", "case", "that"):
            return {"not": self.item(stop)}
        if self.take("both"):
            a = self.item(stop + ("and",))
            if not self.take("and"):
                raise ValueError("both without and")
            b = self.item(stop)
            return {"all": [a, b]}
        if self.take("either"):
            a = self.item(stop + ("or",))
            if not self.take("or"):
                raise ValueError("either without or")
            b = self.item(stop)
            return {"any": [a, b]}
        # list intro: "all of these:", "any one of these:", "three things (come together):"
        j = self.i
        words = []
        while j < len(self.t) and self.t[j] != ":" and len(words) < 6:
            words.append(self.t[j].lower())
            j += 1
        if j < len(self.t) and self.t[j] == ":" and words:
            phrase = " ".join(words)
            kind = None
            if re.match(r"^(?:all|each|every)\s+of\s+these", phrase) or re.search(r"\bthings\b", phrase):
                kind = "all"
            elif re.match(r"^any(?:\s+one)?\s+of\s+these", phrase):
                kind = "any"
            if kind:
                self.i = j + 1
                items = [self.item(stop)]
                while True:
                    save = self.i
                    self.take(",")
                    self.take("and") or self.take("or")
                    if self.i == save or self.i >= len(self.t) or self.peek() in stop:
                        self.i = save
                        break
                    items.append(self.item(stop))
                return {kind: items}
        return self.leaf(stop)

    def leaf(self, stop):
        out = []
        listy = False
        while self.i < len(self.t):
            w = self.peek()
            if w in stop and not listy:
                break
            if w in (",", "and", "or", ";") and not listy:
                break
            if listy and w in (",", "and", "or"):
                # continue only if next real token is a list value
                nxt = self.peek(1) if w == "," else self.peek(1)
                if w == "," and self.peek(1) in ("and", "or"):
                    nxt = self.peek(2)
                raw = self.t[self.i + (2 if (w == "," and self.peek(1) in ("and", "or")) else 1)] if nxt else ""
                if nxt is None or not (re.match(r"^qs\d+$", nxt) or re.match(r"^-?\d+$", nxt)
                                        or nxt in ("true", "false", "null")
                                        or (nxt == "the" and (self.peek(3 if (w == "," and self.peek(1) in ("and", "or")) else 2) or "") in ("number", "string"))
                                        or re.match(r"^[A-Z][A-Z0-9_+-]*$", raw)):
                    break
            out.append(self.t[self.i])
            low = " ".join(x.lower() for x in out[-6:])
            if re.search(r"(?:one|none)\s+of(?:\s+these)?$|ignoring~case:?$|of\s+these$", low):
                listy = True
            self.i += 1
            if listy and self.peek() == ":":
                out.append(":")
                self.i += 1
        if not out:
            raise ValueError("empty leaf")
        return {"_leaf": out}


# ---------------------------------------------------------------- leaves
def _val(tok, q):
    m = re.match(r"^QS(\d+)$", tok)
    if m:
        return q[int(m.group(1))]
    if re.match(r"^-?\d+$", tok):
        return int(tok)
    low = tok.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    raise ValueError(tok)


def _typed_value(s, q):
    """Value text after an operator: 'the number 1', 'the string QS0', QS0, 5000 Taka, true."""
    s = s.strip(" ,.")
    m = re.match(r"^(?:the\s+)?number\s+(-?\d+)", s, re.I)
    if m:
        return int(m.group(1))
    m = re.match(r"^(?:the\s+)?string\s+(QS\d+)", s, re.I)
    if m:
        return _val(m.group(1), q)
    m = re.match(r"^(?:the\s+(?:value|word)\s+)?(QS\d+|-?\d+|true|false|null)\b", s, re.I)
    if m:
        return _val(m.group(1), q)
    raise ValueError("no value: " + s)


def _list_values(s, q):
    if re.search(r"empty\s+list", s, re.I):
        return []
    vals = []
    for m in re.finditer(r"(?i:the\s+number\s+(-?\d+))|(?i:the\s+string\s+(QS\d+))|(QS\d+)|(?<![\w-])(-?\d+)(?![\w-])|\b((?i:true|false|null))\b|\b([A-Z][A-Z0-9_+-]*[A-Z0-9+])(?![\w-])", s):
        if m.group(1):
            vals.append(int(m.group(1)))
        elif m.group(2):
            vals.append(_val(m.group(2), q))
        elif m.group(3):
            vals.append(_val(m.group(3), q))
        elif m.group(4):
            vals.append(int(m.group(4)))
        elif m.group(5):
            vals.append(_val(m.group(5), q))
        elif m.group(6) and not re.match(r"^QS\d+$", m.group(6)):
            vals.append(m.group(6))
    return vals


NUM = r"(-?\d+)(?:\s+(?:taka|tk|minutes?|mins?|times?|days?|hours?|percent|%|payments?|transactions?|logins?|events?|cash-?outs?|agents?|accounts?|senders?|devices?|people|customers?|old))*"
OPS = [
    (re.compile(r"\b(?:is\s+)?(?:at\s+least|no\s+less\s+than)\s+" + NUM, re.I), "gte"),
    (re.compile(r"\b(?:is\s+)?(?:no\s+more\s+than|at\s+most)\s+" + NUM, re.I), "lte"),
    (re.compile(NUM + r"\s+(?:ago\s+)?or\s+more\b", re.I), "gte"),
    (re.compile(NUM + r"\s+(?:ago\s+)?or\s+(?:less|fewer|earlier)\b", re.I), "lte"),
    (re.compile(r"\b(?:is\s+)?more\s+than\s+" + NUM, re.I), "gt"),
    (re.compile(r"\b(?:is\s+)?(?:less|fewer)\s+than\s+" + NUM, re.I), "lt"),
]


def _op_value(s, q):
    """Return (op, value, subject_text) or None."""
    m = re.search(r"\b(?:is|are|was|were)?\s*missing\s+or\s+null\b", s, re.I)
    if m:
        return "is_missing", None, s[:m.start()]
    m = re.search(r"\bcontains?\s+any\s+of\s+these(?:\s+words)?,?\s*(?:ignoring\s+case)?\s*:?(.*)$", s, re.I)
    if m:
        return "contains_any", [v for v in _list_values(m.group(1), q) if isinstance(v, str)], s[:m.start()]
    m = re.search(r"\b(?:is|are)\s+none\s+of(?:\s+these)?\s*:?(.*)$", s, re.I)
    if m:
        return "not_in", _list_values(m.group(1), q), s[:m.start()]
    m = re.search(r"\b(?:is|are)\s+(?:one|any)\s+of(?:\s+these)?\s*:?(.*)$", s, re.I)
    if m:
        return "in", _list_values(m.group(1), q), s[:m.start()]
    m = re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal|is\s+not)\s+(.*)$", s, re.I)
    if m:
        try:
            return "neq", _typed_value(m.group(1), q), s[:m.start()]
        except ValueError:
            pass
    for rx, op in OPS:
        mm = None
        for mm in rx.finditer(s):
            pass  # last occurrence
        if mm:
            subj = s[:mm.start()] + " " + s[mm.end():]
            return op, int(mm.group(1)), subj
    m = re.search(r"\b(?:is\s+equal\s+to|equals|is\s+exactly|is|are|was|of|by(?:\s+the\s+method)?|method|via|through)\s+((?:the\s+(?:number|string)\s+)?(?:QS\d+|-?\d+|true|false|null))\b", s, re.I)
    if m:
        return "eq", _typed_value(m.group(1), q), s[:m.start()] + " " + s[m.end():]
    return None


def _window(s):
    m = re.search(r"\b(?:in|within|during|over)\s+the\s+(?:last\s+|past\s+)?(\d+)\s+minutes?(?:\s+(?:before|leading\s+up\s+to|prior\s+to)\s+(?:this|the\s+current)(?:\s+\w+)?)?", s, re.I)
    if m:
        return int(m.group(1)), s[:m.start()] + " " + s[m.end():]
    return None, s


def _fact_for(subj, W, op, value):
    s = " " + subj.lower() + " "
    has = lambda *ws: all(w in s for w in ws)  # noqa: E731
    anyw = lambda *ws: any(w in s for w in ws)  # noqa: E731
    incl = anyw("counting this", "including this", "this one too", "this one included", "counts too", "plus this", "and this one", "this event too", "this one as well")
    count = anyw("number", "how many", " times", "count") or op in ("gt", "gte", "lt", "lte") and not anyw("total", "sum", "amount", "largest", "biggest", "highest", "maximum", "minutes", "ago", "since")
    total = anyw("total", "sum", "add up", "combined")
    biggest = anyw("largest", "biggest", "highest", "maximum", "max ")
    minutes_since = anyw("minutes ago", " ago", "since", "minutes have passed", "minutes passed", "how long") or (op in ("gt", "gte", "lt", "lte") and "minute" in s and W is None)
    if "undefined" in s or anyw("risk score", "score"):
        return "undefined.unparsed"
    # --- features keyed on SIM / device change / reset / logins
    if anyw("sim"):
        return "f.mins_since_sim_swap"
    if anyw("password", "reset"):
        if anyw("method", "how ", "way") or isinstance(value, str) or (
                isinstance(value, list) and any(isinstance(v, str) for v in value)):
            return "f.last_reset_method"
        return "f.mins_since_reset"
    if anyw("device change", "changed device", "changed their device", "changed the device", "moved the account", "moved their account", "switched device", "device was changed", "changed devices", "changed phones"):
        if minutes_since or op in ("gt", "gte", "lt", "lte"):
            return "f.mins_since_device_change"
        return "f.new_device"
    if anyw("new device"):
        return "f.new_device"
    if anyw("log in", "login", "logged in", "log-in", "sign in", "signed in"):
        failed = anyw("fail", "unsuccessful", "did not work", "didn't work", "wrong")
        if anyw("different devices", "distinct devices", "devices"):
            return "f.devices_60m" if W == 60 else "undefined.devices"
        if anyw("different customers", "different people", "distinct customers", "people", "customers") and anyw("device") and ("LOGORTR" in subj or "TRORLOG" in subj or "transfer" in s):
            return "f.dev_people_60m" if W == 60 else "undefined.dev_people"
        if failed:
            if minutes_since and W is None:
                return "f.mins_since_fail"
            if anyw("device", "phone") and not anyw("customer has", "customer failed", "they have failed"):
                return "f.dev_fail_30m" if W == 30 else "undefined.dev_fail"
            if W == 25:
                return "f.failed_25m"
            if W in (20, 30, 45, 60):
                return f"f.failed_logins_{W}m"
            return "undefined.failed_logins"
        if minutes_since and W is None:
            return "f.mins_since_login"
        if total:
            return "f.cust_amt_60m" if W == 60 else "undefined.cust_amt"
    if ("TRORLOG" in subj or "LOGORTR" in subj):
        if anyw("different", "distinct", "people", "customers"):
            return "f.dev_people_60m" if W == 60 else "undefined.dev_people"
        if total or anyw("amount"):
            return "f.cust_amt_60m" if W == 60 else "undefined.cust_amt"
    # --- beneficiary
    if anyw("beneficiary", "saved as a payee", "added as a payee", "added the payee", "added this payee", "saved this payee", "saved the payee"):
        return "counterparty.mins_since_beneficiary_add"
    # --- outgoing payments (four kinds)
    if "OUTPAY" in subj:
        if minutes_since and W is None:
            return "f.mins_since_out"
        if total or anyw("amount"):
            if W == 30 and incl:
                return "f.out_sum_30m_inc"
            return f"f.out_sum_{W}m" if W in (15, 30, 60, 90) else "undefined.out_sum"
        if W == 60:
            return "f.out_cnt_60m"
        return f"f.out_count_{W}m" if W in (10, 15, 20, 25, 30) else "undefined.out_count"
    if anyw("memo", "note") and anyw("last", "latest", "previous", "earlier", "most recent"):
        if "TRORCASH" in subj or anyw("cash-out", "cashout", "cash out"):
            return "f.last_out_memo"
        return "f.last_memo"
    if "TRORCASH" in subj:
        return "f.dev_big_60m" if W == 60 else "undefined.dev_big"
    # --- MFS cash-outs
    if W is not None and anyw("cash-out", "cashout", "cash out"):
        if anyw("agent"):
            return "f.agents_90m" if W == 90 else "undefined.agents"
        if biggest:
            return "f.cash_max_45m" if W == 45 else "undefined.cash_max"
        if W == 60:
            return "f.cash_count_60m"
        if W == 10:
            return "f.cashouts_10m"
        return "undefined.cash_count"
    # --- card payments
    if W is not None and anyw("card payment", "card transaction", "card purchase", "card charge", "card"):
        if biggest:
            return {120: "f.card_max_120m", 30: "f.card_max_30m"}.get(W, "undefined.card_max")
        if anyw("small", " 100 "):
            return "f.small_card_10m" if W == 10 else "undefined.small_card"
        return {30: "f.card_30m", 5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m"}.get(W, "undefined.card_count")
    if W is not None and anyw("bill payment", "bills"):
        return "f.bills_20m" if W == 20 else "undefined.bills"
    # --- payee-account features
    if W is not None and anyw("different accounts", "different senders", "distinct accounts", "different payers", "accounts", "senders", "payers"):
        if W == 15:
            return "f.senders_15m"
        if W == 30:
            return "f.cp_senders_30m"
        if W == 60:
            return "f.senders_to_cp_60m" if incl else "f.payers_60m"
        return "undefined.senders"
    if W is not None and anyw("transfer"):
        if biggest:
            return "f.tr_max_60m" if W == 60 else "undefined.tr_max"
        if anyw("never paid", "new payee", "first time", "not paid before", "no first", "first-time"):
            return "f.out_new_sum_90m" if W == 90 else "undefined.out_new_sum"
    if W is not None:
        return "undefined.window_" + str(W)
    # --- memos of earlier events
    if anyw("memo", "note"):
        if anyw("last", "latest", "previous", "earlier", "most recent"):
            if anyw("cash-out", "cashout", "cash out"):
                return "f.last_out_memo"
            return "f.last_memo"
        return "event.memo"
    # --- built-ins
    if anyw("percent", "%", "times the", "pct"):
        return "txn.amount_pct_of_monthly_avg"
    if anyw("balance", "could still spend", "available"):
        return "account.balance"
    if anyw("hour", "o'clock", "clock"):
        return "txn.hour"
    if anyw("confirmed", "fraudster", "known fraud"):
        return "counterparty.confirmed_fraud"
    if anyw("first paid", "first seen", "first sent", "days ago", "days since"):
        return "counterparty.first_seen_days"
    if anyw("never paid", "new payee", "paid before", "never sent", "is new"):
        return "counterparty.is_new"
    if anyw("home"):
        if anyw("home city", "home district", "usual city", "usual district", "home geo", "home town", "hometown") and isinstance(value, str):
            return "event.customer.home_geo"
        return "txn.geo_is_home"
    # --- event fields
    if anyw("average monthly", "monthly outgoing", "monthly average"):
        return "event.customer.avg_monthly_out"
    if anyw("account age", "account was opened", "opened", "account is", "days old"):
        return "event.customer.account_age_days"
    if anyw("last active", "inactive", "active"):
        return "event.customer.last_active_days"
    if anyw("segment"):
        return "event.customer.segment"
    if anyw("age band", "age group", "aged", " age "):
        return "event.customer.age_band"
    if anyw("merchant"):
        if anyw("country"):
            return "event.merchant.country"
        if anyw("category", "sells", "kind", "type"):
            return "event.merchant.category"
        return "event.merchant.id"
    if anyw("entry mode", "entry"):
        return "event.entry_mode"
    if anyw("biller", "bill category", "kind of bill", "bill type", "type of bill"):
        return "event.biller_category"
    if anyw("agent"):
        return "event.agent_id"
    if anyw("card"):
        return "event.card_id"
    if anyw("source country", "came from", "sent from", "remittance"):
        return "event.source_country"
    if anyw("salary", "employer", "paid the salary", "source"):
        return "event.source"
    if anyw("rail"):
        return "event.rail"
    if anyw("payee") or anyw("counterparty", "recipient", "receiving"):
        if anyw("bank"):
            return "event.counterparty.bank"
        if anyw("name"):
            return "event.counterparty.name"
        return "event.counterparty.account_id"
    if anyw("customer id", "customer's id", "customer identifier"):
        return "event.customer.id"
    if anyw("account id", "account number", "own account"):
        return "event.account_id"
    if anyw("device"):
        return "event.device_id"
    if anyw("city", "district", "place", "geo", "where", "location", "made in", "made from"):
        return "event.geo"
    if anyw("event type", "type of event", "kind of event"):
        return "event.type"
    if anyw("amount", "taka", "sum", "value"):
        return "event.amount"
    return "undefined.unparsed"


def _implicit(s, q):
    """Leaves without an explicit comparison: enum words and boolean statements."""
    low = " " + s.lower() + " "
    neg = bool(re.search(r"\b(?:not|never been|isn't|aren't|wasn't)\b", low)) and "never paid" not in low
    m = re.search(r"\baged?\s+(?:between\s+)?(\d\d)\s*(?:-|to|and)\s*(\d\d)\b", low)
    if m:
        return {"fact": "event.customer.age_band", "op": "eq", "value": f"{m.group(1)}-{m.group(2)}"}
    if re.search(r"\b(?:aged?\s+)?60\s*(?:\+|or\s+(?:more|older|over|above)|and\s+(?:over|above))", low):
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    for r in RAILS:
        if re.search(rf"\b{r.lower()}\b", low):
            return {"fact": "event.rail", "op": "neq" if neg else "eq", "value": r}
    if re.search(r"\bonline\b", low):
        return {"fact": "event.entry_mode", "op": "neq" if neg else "eq", "value": "ONLINE"}
    if re.search(r"point of sale|\bpos\b|in person|in-person", low):
        return {"fact": "event.entry_mode", "op": "neq" if neg else "eq", "value": "POS"}
    if re.search(r"confirmed|fraudster", low):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not neg}
    if re.search(r"never paid|never sent|new payee|not paid before|first time", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"paid (?:this payee |them )?before|has paid|known payee", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"\bhome\b", low):
        away = bool(re.search(r"away from|outside|not (?:in|at|from)|other than", low))
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not away}
    for word, seg in SEGMENTS.items():
        if re.search(rf"\b{re.escape(word)}\b", low) and ("customer" in low or "segment" in low or "account" in low):
            return {"fact": "event.customer.segment", "op": "neq" if neg else "eq", "value": seg}
    for word, typ in TYPES:
        if re.search(rf"\b(?:it's|it is|is|this is)\s+(?:an?\s+)?{word}", low):
            return {"fact": "event.type", "op": "neq" if neg else "eq", "value": typ}
    return None


def compile_leaf(words, q):
    s = " ".join(words).replace("~", " ")
    s = re.sub(r"\s+([,:;])", r"\1", s)
    W, rest = _window(s)
    # strip in-feature thresholds that are part of the feature definition
    rest = re.sub(r"\b(?:of|for|worth)?\s*(?:at\s+least\s+)?10000\s+taka\s+(?:or\s+more\s+)?(?:each\s+)?", " ", rest, flags=re.I) if "TRORCASH" in rest else rest
    rest2 = rest
    if W == 10 and re.search(r"card", rest, re.I):
        rest2 = re.sub(r"\b(?:of|for|worth)?\s*(?:at\s+most\s+100|100\s+taka\s+or\s+less|no\s+more\s+than\s+100)(\s+taka)?", " small 100 ", rest, flags=re.I)
    if re.search(r"\baged?\b|age\s+band|age\s+group", s, re.I):
        imp = _implicit(s, q)
        if imp and imp["fact"] == "event.customer.age_band":
            return imp
    ov = _op_value(rest2, q)
    if ov is None:
        imp = _implicit(s, q)
        if imp:
            return imp
        raise ValueError("cannot parse leaf: " + s)
    op, value, subj = ov
    extra = " minutes ago " if (W is None and re.search(r"\bago\b|\bsince\b", rest2, re.I)) else ""
    fact = _fact_for(subj + extra + (" small 100 " if "small 100" in rest2 else ""), W, op, value)
    # enum words for eq against enum facts said in plain words
    return {"fact": fact, "op": op, "value": value}


def _build(node, q):
    if "_leaf" in node:
        return compile_leaf(node["_leaf"], q)
    k = next(iter(node))
    if k == "not":
        return {"not": _build(node["not"], q)}
    return {k: [_build(c, q) for c in node[k]]}


def parse_condition(text):
    p = P(_norm(text))
    ct = _condition_text(p.text)
    if re.search(r"empty\s+list\s+of\s+conditions", ct, re.I):
        if re.match(r"^\s*(?:any|either)", ct, re.I) or "never true" in ct.lower():
            return {"any": []}
        return {"all": []}
    toks = _tokens(ct)
    ps = Parser(toks)
    tree = ps.expr()
    if ps.i < len(toks):
        raise ValueError("trailing tokens: " + " ".join(toks[ps.i:]))
    return _build(tree, p.q)


def parse_rule(text, regex_outcome):
    ro = regex_outcome(text)
    if "decision" not in ro or "reason" not in ro or "stop" not in ro:
        raise ValueError("outcome not found")
    return {"when": parse_condition(text),
            "then": {"decision": ro["decision"], "reason": ro["reason"],
                     "freeze": bool(ro.get("freeze")) and ro["decision"] == "DECLINE"},
            "stop": ro["stop"]}
