"""Request validation contract for Night Watch events (owned by feat/validator-tests)."""

from __future__ import annotations

from datetime import date, datetime
import json
import re
from typing import Any

EVENT_TYPES: frozenset[str] = frozenset(
    {
        "SESSION_START",
        "SESSION_END",
        "RULES_UPDATE",
        "ANALYST_VERDICT",
        "BENEFICIARY_ADD",
        "BILL_PAY",
        "CARD_TXN",
        "DEVICE_CHANGE",
        "LOGIN",
        "MFS_CASHOUT",
        "PASSWORD_RESET",
        "REMITTANCE_IN",
        "SALARY_CREDIT",
        "SIM_SWAP",
        "TRANSFER",
    }
)

MONEY_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
    }
)

VALID_SEGMENTS: frozenset[str] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
VALID_AGE_BANDS: frozenset[str] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
VALID_RAILS: frozenset[str] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES: frozenset[str] = frozenset({"ONLINE", "POS"})
VALID_VERDICTS: frozenset[str] = frozenset({"FRAUD", "LEGIT"})
VALID_RULE_DECISIONS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})

_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ValidationError(Exception):
    """Raised when an incoming /decide request fails schema or field validation."""

    def __init__(self, status_code: int, code: str) -> None:
        self.status_code = status_code
        self.code = code
        super().__init__(code)


def _reject_constant(value: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {value}")


def validate_raw_json(raw_bytes: bytes) -> dict:
    """Parse raw request bytes into a JSON object or raise MALFORMED_JSON."""
    try:
        text = raw_bytes.decode("utf-8")
        data = json.loads(text, parse_constant=_reject_constant)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return data


def is_strict_int(v: Any) -> bool:
    """Return True iff v is an int and not a bool."""
    return isinstance(v, int) and not isinstance(v, bool)


def is_pos_int(v: Any) -> bool:
    """Return True iff v is a strict integer > 0."""
    return is_strict_int(v) and v > 0


def is_nonneg_int(v: Any) -> bool:
    """Return True iff v is a strict integer >= 0."""
    return is_strict_int(v) and v >= 0


def is_nonempty_str(v: Any) -> bool:
    """Return True iff v is a non-empty string."""
    return isinstance(v, str) and len(v) > 0


def is_valid_ts(v: Any) -> bool:
    """Return True iff v is YYYY-MM-DDTHH:MM:SS+06:00 and a valid calendar timestamp."""
    if not isinstance(v, str) or _TS_RE.fullmatch(v) is None:
        return False
    try:
        datetime.fromisoformat(v)
    except ValueError:
        return False
    return True


def is_valid_date(v: Any) -> bool:
    """Return True iff v is YYYY-MM-DD and a valid calendar date."""
    if not isinstance(v, str) or _DATE_RE.fullmatch(v) is None:
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def require_key(obj: dict[str, Any], key: str) -> Any:
    """Require key to exist in obj with a non-None value, else raise MISSING_FIELD."""
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _require_nonempty_str(val: Any) -> None:
    if not is_nonempty_str(val):
        raise ValidationError(400, "INVALID_FIELD")


def _require_pos_int(val: Any) -> None:
    if not is_pos_int(val):
        raise ValidationError(400, "INVALID_FIELD")


def _require_nonneg_int(val: Any) -> None:
    if not is_nonneg_int(val):
        raise ValidationError(400, "INVALID_FIELD")


def _require_ts(val: Any) -> None:
    if not is_valid_ts(val):
        raise ValidationError(400, "INVALID_FIELD")


def _require_enum(val: Any, allowed: frozenset[str]) -> None:
    if not isinstance(val, str) or val not in allowed:
        raise ValidationError(400, "INVALID_FIELD")


def _validate_optional_memo(payload: dict[str, Any]) -> None:
    if "memo" in payload and payload["memo"] is not None:
        if not isinstance(payload["memo"], str):
            raise ValidationError(400, "INVALID_FIELD")


def validate_customer(cust: Any) -> None:
    """Validate the customer block against Problem Statement §7.5."""
    if not isinstance(cust, dict):
        raise ValidationError(400, "INVALID_FIELD")
    for key in (
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    ):
        require_key(cust, key)

    _require_nonempty_str(cust["id"])
    _require_enum(cust["segment"], VALID_SEGMENTS)
    _require_enum(cust["age_band"], VALID_AGE_BANDS)
    _require_nonneg_int(cust["account_age_days"])
    _require_nonneg_int(cust["last_active_days"])
    _require_nonneg_int(cust["avg_monthly_out"])
    _require_nonempty_str(cust["home_geo"])


def _validate_ruleset(rules_obj: Any) -> None:
    if not isinstance(rules_obj, dict):
        raise ValidationError(400, "INVALID_FIELD")
    version = require_key(rules_obj, "version")
    default = require_key(rules_obj, "default")
    rules_list = require_key(rules_obj, "rules")

    if not isinstance(version, str):
        raise ValidationError(400, "INVALID_FIELD")
    if not isinstance(default, dict):
        raise ValidationError(400, "INVALID_FIELD")
    decision = require_key(default, "decision")
    reason = require_key(default, "reason")
    _require_enum(decision, VALID_RULE_DECISIONS)
    if not isinstance(reason, str):
        raise ValidationError(400, "INVALID_FIELD")
    if not isinstance(rules_list, list):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_session_start(payload: dict[str, Any]) -> None:
    config = require_key(payload, "config")
    if not isinstance(config, dict):
        raise ValidationError(400, "INVALID_FIELD")

    for key in (
        "night_start",
        "night_end",
        "hold_capacity_per_hour",
        "gap_timeout_ms",
        "accounts",
        "rules",
    ):
        require_key(config, key)

    _require_ts(config["night_start"])
    _require_ts(config["night_end"])
    _require_nonneg_int(config["hold_capacity_per_hour"])
    _require_pos_int(config["gap_timeout_ms"])

    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise ValidationError(400, "INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD")
        account_id = require_key(acc, "account_id")
        customer_id = require_key(acc, "customer_id")
        balance = require_key(acc, "balance")
        _require_nonempty_str(account_id)
        _require_nonempty_str(customer_id)
        _require_nonneg_int(balance)

    _validate_ruleset(config["rules"])


def _validate_beneficiary(beneficiary: Any) -> None:
    if not isinstance(beneficiary, dict):
        raise ValidationError(400, "INVALID_FIELD")
    for key in ("account_id", "bank", "name"):
        require_key(beneficiary, key)
    _require_nonempty_str(beneficiary["account_id"])
    _require_nonempty_str(beneficiary["bank"])
    _require_nonempty_str(beneficiary["name"])


def _validate_merchant(merchant: Any) -> None:
    if not isinstance(merchant, dict):
        raise ValidationError(400, "INVALID_FIELD")
    for key in ("id", "category", "country"):
        require_key(merchant, key)
    _require_nonempty_str(merchant["id"])
    _require_nonempty_str(merchant["category"])
    _require_nonempty_str(merchant["country"])


def _validate_counterparty(counterparty: Any) -> None:
    if not isinstance(counterparty, dict):
        raise ValidationError(400, "INVALID_FIELD")
    for key in ("account_id", "bank", "name"):
        require_key(counterparty, key)
    if "first_seen" not in counterparty:
        raise ValidationError(400, "MISSING_FIELD")

    _require_nonempty_str(counterparty["account_id"])
    _require_nonempty_str(counterparty["bank"])
    _require_nonempty_str(counterparty["name"])

    first_seen = counterparty["first_seen"]
    if first_seen is not None and not is_valid_date(first_seen):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_event_body(event_type: str, payload: dict[str, Any]) -> None:
    if event_type == "SESSION_START":
        _validate_session_start(payload)
        return
    if event_type == "SESSION_END":
        return
    if event_type == "RULES_UPDATE":
        _validate_ruleset(require_key(payload, "rules"))
        return
    if event_type == "ANALYST_VERDICT":
        ref_seq = require_key(payload, "ref_seq")
        verdict = require_key(payload, "verdict")
        _require_pos_int(ref_seq)
        _require_enum(verdict, VALID_VERDICTS)
        return

    # All remaining event types require customer
    customer = require_key(payload, "customer")

    if event_type == "SIM_SWAP":
        validate_customer(customer)
        return

    if event_type == "BENEFICIARY_ADD":
        beneficiary = require_key(payload, "beneficiary")
        validate_customer(customer)
        _validate_beneficiary(beneficiary)
        return

    if event_type == "DEVICE_CHANGE":
        old_dev = require_key(payload, "old_device_id")
        new_dev = require_key(payload, "new_device_id")
        validate_customer(customer)
        _require_nonempty_str(old_dev)
        _require_nonempty_str(new_dev)
        return

    if event_type == "LOGIN":
        device_id = require_key(payload, "device_id")
        geo = require_key(payload, "geo")
        success = require_key(payload, "success")
        validate_customer(customer)
        _require_nonempty_str(device_id)
        _require_nonempty_str(geo)
        if not isinstance(success, bool):
            raise ValidationError(400, "INVALID_FIELD")
        return

    if event_type == "PASSWORD_RESET":
        device_id = require_key(payload, "device_id")
        method = require_key(payload, "method")
        validate_customer(customer)
        _require_nonempty_str(device_id)
        _require_nonempty_str(method)
        return

    if event_type == "BILL_PAY":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        biller_category = require_key(payload, "biller_category")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_nonempty_str(biller_category)
        return

    if event_type == "CARD_TXN":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        card_id = require_key(payload, "card_id")
        merchant = require_key(payload, "merchant")
        entry_mode = require_key(payload, "entry_mode")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_nonempty_str(card_id)
        _validate_merchant(merchant)
        _require_enum(entry_mode, VALID_ENTRY_MODES)
        return

    if event_type == "MFS_CASHOUT":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        agent_id = require_key(payload, "agent_id")
        geo = require_key(payload, "geo")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_nonempty_str(agent_id)
        _require_nonempty_str(geo)
        _validate_optional_memo(payload)
        return

    if event_type == "REMITTANCE_IN":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        source_country = require_key(payload, "source_country")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_nonempty_str(source_country)
        return

    if event_type == "SALARY_CREDIT":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        source = require_key(payload, "source")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_nonempty_str(source)
        return

    if event_type == "TRANSFER":
        account_id = require_key(payload, "account_id")
        amount = require_key(payload, "amount")
        rail = require_key(payload, "rail")
        device_id = require_key(payload, "device_id")
        geo = require_key(payload, "geo")
        counterparty = require_key(payload, "counterparty")
        validate_customer(customer)
        _require_nonempty_str(account_id)
        _require_pos_int(amount)
        _require_enum(rail, VALID_RAILS)
        _require_nonempty_str(device_id)
        _require_nonempty_str(geo)
        _validate_counterparty(counterparty)
        _validate_optional_memo(payload)
        return


def validate_event(payload: dict, known_sessions: dict[str, set[str]]) -> None:
    """Validate an event payload against Problem Statement §7 & §8.4."""
    if not isinstance(payload, dict):
        raise ValidationError(400, "MALFORMED_JSON")

    # 1. Envelope presence (MISSING_FIELD)
    for key in ("session_id", "seq", "type", "ts", "received_at"):
        require_key(payload, key)

    # 2. Envelope type check (INVALID_FIELD / UNKNOWN_TYPE)
    event_type = payload["type"]
    if not isinstance(event_type, str):
        raise ValidationError(400, "INVALID_FIELD")
    if event_type not in EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")

    # 3. Envelope field types (INVALID_FIELD)
    _require_nonempty_str(payload["session_id"])
    _require_pos_int(payload["seq"])
    _require_ts(payload["ts"])
    _require_ts(payload["received_at"])

    # 4. Session existence (UNKNOWN_SESSION)
    session_id = payload["session_id"]
    if event_type != "SESSION_START" and session_id not in known_sessions:
        raise ValidationError(400, "UNKNOWN_SESSION")

    # 5. Event-type-specific required fields & nested block validation
    _validate_event_body(event_type, payload)

    # 6. Account existence (UNKNOWN_ACCOUNT)
    if event_type in MONEY_EVENT_TYPES:
        valid_accounts = known_sessions[session_id]
        if payload["account_id"] not in valid_accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if (
            event_type == "TRANSFER"
            and payload["rail"] == "INTERNAL"
            and payload["counterparty"]["account_id"] not in valid_accounts
        ):
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
