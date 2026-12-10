"""OpenAPI (JSON Schema) documentation for POST /decide.

Documentation only: /decide still reads the raw body itself, so validation and error codes
(MALFORMED_JSON, MISSING_FIELD, ...) are exactly as in app/validation.py.
"""

TS = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$",
      "example": "2026-12-10T23:20:00+06:00"}
STR = {"type": "string"}
INT = {"type": "integer"}

CUSTOMER = {
    "type": "object",
    "required": ["id", "segment", "age_band", "account_age_days", "last_active_days",
                 "avg_monthly_out", "home_geo"],
    "properties": {
        "id": STR,
        "segment": {"type": "string", "enum": ["STUDENT", "SALARIED", "BUSINESS", "ELDERLY",
                                               "EXPAT_FAMILY", "GENERAL"]},
        "age_band": {"type": "string", "enum": ["18-25", "26-35", "36-45", "46-59", "60+"]},
        "account_age_days": {"type": "integer", "minimum": 0},
        "last_active_days": {"type": "integer", "minimum": 0},
        "avg_monthly_out": {"type": "integer", "minimum": 0},
        "home_geo": STR,
    },
}

RULESET = {
    "type": "object",
    "required": ["version", "default", "rules"],
    "properties": {
        "version": STR,
        "default": {"type": "object", "required": ["decision", "reason"],
                    "properties": {"decision": {"type": "string", "enum": ["APPROVE", "HOLD", "DECLINE"]},
                                   "reason": STR}},
        "rules": {"type": "array", "items": {
            "type": "object", "required": ["id", "priority", "enabled", "text"],
            "properties": {"id": STR, "priority": INT, "enabled": {"type": "boolean"},
                           "text": {"type": "string", "description": "The rule, spoken in English"}}}},
    },
}

AMOUNT = {"type": "integer", "minimum": 1, "description": "Positive whole Taka"}
MEMO = {"type": ["string", "null"], "description": "Optional; may be absent or null"}


def _ev(type_name, required, props, description):
    return {
        "type": "object",
        "description": description,
        "required": ["session_id", "seq", "type", "ts", "received_at", *required],
        "properties": {
            "session_id": STR,
            "seq": {"type": "integer", "minimum": 1},
            "type": {"const": type_name},
            "ts": TS,
            "received_at": TS,
            **props,
        },
    }


EVENTS = [
    _ev("SESSION_START", ["config"], {"config": {
        "type": "object",
        "required": ["night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
                     "accounts", "rules"],
        "properties": {
            "night_start": TS, "night_end": TS,
            "hold_capacity_per_hour": {"type": "integer", "minimum": 0},
            "gap_timeout_ms": {"type": "integer", "minimum": 0},
            "accounts": {"type": "array", "items": {
                "type": "object", "required": ["account_id", "customer_id", "balance"],
                "properties": {"account_id": STR, "customer_id": STR, "balance": INT}}},
            "rules": RULESET}}}, "Starts a night (seq 1)"),
    _ev("RULES_UPDATE", ["rules"], {"rules": RULESET}, "A complete new ruleset"),
    _ev("SESSION_END", [], {}, "Ends a night (seq N)"),
    _ev("TRANSFER", ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT,
        "rail": {"type": "string", "enum": ["NPSB", "BEFTN", "RTGS", "INTERNAL"]},
        "device_id": STR, "geo": STR, "memo": MEMO,
        "counterparty": {"type": "object", "required": ["account_id", "bank", "name", "first_seen"],
                         "properties": {"account_id": STR, "bank": STR, "name": STR,
                                        "first_seen": {"type": ["string", "null"], "format": "date"}}}},
        "Money out"),
    _ev("MFS_CASHOUT", ["customer", "account_id", "amount", "agent_id", "geo"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT, "agent_id": STR, "geo": STR,
        "memo": MEMO}, "Money out"),
    _ev("CARD_TXN", ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT, "card_id": STR,
        "merchant": {"type": "object", "required": ["id", "category", "country"],
                     "properties": {"id": STR, "category": STR, "country": STR}},
        "entry_mode": {"type": "string", "enum": ["ONLINE", "POS"]}}, "Money out"),
    _ev("BILL_PAY", ["customer", "account_id", "amount", "biller_category"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT, "biller_category": STR}, "Money out"),
    _ev("SALARY_CREDIT", ["customer", "account_id", "amount", "source"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT, "source": STR}, "Money in"),
    _ev("REMITTANCE_IN", ["customer", "account_id", "amount", "source_country"], {
        "customer": CUSTOMER, "account_id": STR, "amount": AMOUNT, "source_country": STR}, "Money in"),
    _ev("LOGIN", ["customer", "device_id", "geo", "success"], {
        "customer": CUSTOMER, "device_id": STR, "geo": STR, "success": {"type": "boolean"}}, "Non-money"),
    _ev("DEVICE_CHANGE", ["customer", "old_device_id", "new_device_id"], {
        "customer": CUSTOMER, "old_device_id": STR, "new_device_id": STR}, "Non-money"),
    _ev("PASSWORD_RESET", ["customer", "device_id", "method"], {
        "customer": CUSTOMER, "device_id": STR, "method": STR}, "Non-money"),
    _ev("SIM_SWAP", ["customer"], {"customer": CUSTOMER}, "Non-money"),
    _ev("BENEFICIARY_ADD", ["customer", "beneficiary"], {
        "customer": CUSTOMER,
        "beneficiary": {"type": "object", "required": ["account_id", "bank", "name"],
                        "properties": {"account_id": STR, "bank": STR, "name": STR}}}, "Non-money"),
    _ev("ANALYST_VERDICT", ["ref_seq", "verdict"], {
        "ref_seq": {"type": "integer", "minimum": 1},
        "verdict": {"type": "string", "enum": ["FRAUD", "LEGIT"]}}, "Verdict on an earlier event"),
]

DECIDE_REQUEST = {
    "title": "Event",
    "oneOf": EVENTS,
    "discriminator": {"propertyName": "type"},
}

DECISION_RESPONSE = {
    "title": "Decision",
    "type": "object",
    "required": ["decision", "reason_codes", "matched_rules", "actions"],
    "properties": {
        "decision": {"type": "string", "enum": ["APPROVE", "HOLD", "DECLINE", "ACK"]},
        "reason_codes": {"type": "array", "items": {"type": "string", "enum": [
            "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
            "DORMANT_REACTIVATION", "NONE", "ACCOUNT_FROZEN", "INSUFFICIENT_FUNDS",
            "HOLD_CAPACITY_EXCEEDED"]}},
        "matched_rules": {"type": "array", "items": STR, "description": "Rule ids in evaluation order"},
        "actions": {"type": "array", "maxItems": 1, "items": {
            "type": "object", "required": ["type", "account_id"],
            "properties": {"type": {"const": "FREEZE"}, "account_id": STR}}},
        "balance_after": {"type": "integer", "description": "Money events only"},
        "facts": {"type": "object", "additionalProperties": True,
                  "description": "Every fact/feature the enabled live rules read; null when missing"},
        "explanation": {"type": "string", "description": "Money events only"},
    },
    "example": {"decision": "HOLD", "reason_codes": ["ACCOUNT_TAKEOVER"], "matched_rules": ["R-ATO-03"],
                "actions": [], "balance_after": 65000,
                "facts": {"f.mins_since_sim_swap": 15, "counterparty.is_new": True,
                          "f.out_count_10m": 0, "f.failed_logins_45m": 2},
                "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: ..."},
}


def _error(codes):
    return {"type": "object", "required": ["error"],
            "properties": {"error": {"type": "string", "enum": codes}}}


DECIDE_OPENAPI_EXTRA = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": DECIDE_REQUEST}},
    },
}

DECIDE_RESPONSES = {
    200: {"description": "Decision (money events) or ACK (everything else)",
          "content": {"application/json": {"schema": DECISION_RESPONSE}}},
    400: {"description": "Invalid event (changes no state, does not take its seq's turn)",
          "content": {"application/json": {"schema": _error(
              ["MALFORMED_JSON", "MISSING_FIELD", "INVALID_FIELD", "UNKNOWN_TYPE",
               "UNKNOWN_SESSION", "UNKNOWN_ACCOUNT"])}}},
    409: {"description": "Seq conflict",
          "content": {"application/json": {"schema": _error(["PAYLOAD_MISMATCH", "STALE_SEQ"])}}},
    422: {"description": "Ruleset could not be compiled (SESSION_START / RULES_UPDATE only)",
          "content": {"application/json": {"schema": _error(["COMPILATION_FAILED"])}}},
}
