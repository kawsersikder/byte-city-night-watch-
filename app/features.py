"""Official Keyword Table, 8 built-in facts, 49 f.* features, and semantic feature lookup."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

DHAKA_TZ = timezone(timedelta(hours=6))


class _MissingType:
    """Sentinel representing a missing or non-applicable fact value."""

    def __repr__(self) -> str:
        return "MISSING"


MISSING = _MissingType()

MONEY_OUT_TYPES: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_EVENT_TYPES: frozenset[str] = MONEY_OUT_TYPES | MONEY_IN_TYPES

ALL_EVENT_TYPES: frozenset[str] = frozenset({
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
})

VALID_EVENT_FIELDS: frozenset[str] = frozenset({
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
})

BUILTIN_FACTS: frozenset[str] = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})

VALID_REASON_CODES: frozenset[str] = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})


_COMMON_CUST_FIELDS: frozenset[str] = frozenset({
    "event.type",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
})

EVENT_TYPE_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    "SESSION_START": frozenset({"event.type"}),
    "SESSION_END": frozenset({"event.type"}),
    "RULES_UPDATE": frozenset({"event.type"}),
    "ANALYST_VERDICT": frozenset({"event.type", "event.ref_seq", "event.verdict"}),
    "SIM_SWAP": _COMMON_CUST_FIELDS,
    "DEVICE_CHANGE": _COMMON_CUST_FIELDS | frozenset({"event.old_device_id", "event.new_device_id"}),
    "LOGIN": _COMMON_CUST_FIELDS | frozenset({"event.device_id", "event.geo", "event.success"}),
    "PASSWORD_RESET": _COMMON_CUST_FIELDS | frozenset({"event.device_id", "event.method"}),
    "BENEFICIARY_ADD": _COMMON_CUST_FIELDS | frozenset({
        "event.beneficiary.account_id",
        "event.beneficiary.bank",
        "event.beneficiary.name",
    }),
    "BILL_PAY": _COMMON_CUST_FIELDS | frozenset({"event.account_id", "event.amount", "event.biller_category"}),
    "SALARY_CREDIT": _COMMON_CUST_FIELDS | frozenset({"event.account_id", "event.amount", "event.source"}),
    "REMITTANCE_IN": _COMMON_CUST_FIELDS | frozenset({"event.account_id", "event.amount", "event.source_country"}),
    "CARD_TXN": _COMMON_CUST_FIELDS | frozenset({
        "event.account_id",
        "event.amount",
        "event.card_id",
        "event.merchant.id",
        "event.merchant.category",
        "event.merchant.country",
        "event.entry_mode",
    }),
    "MFS_CASHOUT": _COMMON_CUST_FIELDS | frozenset({
        "event.account_id",
        "event.amount",
        "event.agent_id",
        "event.geo",
        "event.memo",
    }),
    "TRANSFER": _COMMON_CUST_FIELDS | frozenset({
        "event.account_id",
        "event.amount",
        "event.rail",
        "event.device_id",
        "event.geo",
        "event.counterparty.account_id",
        "event.counterparty.bank",
        "event.counterparty.name",
        "event.counterparty.first_seen",
        "event.memo",
    }),
}


def parse_ts(ts_str: str) -> datetime:
    """Parse ISO-8601 timestamp into timezone-aware Dhaka datetime."""
    dt = datetime.fromisoformat(ts_str)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=DHAKA_TZ)
    return dt.astimezone(DHAKA_TZ)


def get_nested(obj: Any, dotted_path: str) -> Any:
    """Traverse a dotted path on nested dicts, returning MISSING if absent or None."""
    cur = obj
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    if cur is None:
        return MISSING
    return cur


def get_event_field(event: dict[str, Any], keyword: str) -> Any:
    """Read an official event.<path> field from an event dict, else MISSING."""
    if keyword not in VALID_EVENT_FIELDS:
        return MISSING
    ev_type = event.get("type")
    if isinstance(ev_type, str) and ev_type in EVENT_TYPE_ALLOWED_FIELDS:
        if keyword not in EVENT_TYPE_ALLOWED_FIELDS[ev_type]:
            return MISSING
    return get_nested(event, keyword[len("event."):])


def _join_key_path(join_key: str) -> str:
    """Map logical join key name to dotted event path."""
    if join_key == "customer.id":
        return "customer.id"
    if join_key == "counterparty.account_id":
        return "counterparty.account_id"
    return join_key


def _is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass(frozen=True)
class FeatureDef:
    """Exact specification of one f.* feature from the Keyword Table."""

    name: str
    agg: str  # count, sum, max, count_distinct, last, mins_since
    event_types: frozenset[str]
    join_key: str  # account_id, customer.id, card_id, device_id, counterparty.account_id
    window_minutes: int  # 0 for last / mins_since
    include_current: bool
    value_field: str | None = None
    filter_tag: str = "none"
    predicate: Callable[[dict[str, Any]], bool] | None = None
    default_if_empty: Any = 0


def _pred_amount_gte_10000(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return _is_strict_int(amt) and amt >= 10000


def _pred_amount_lte_100(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return _is_strict_int(amt) and amt <= 100


def _pred_login_failed(ev: dict[str, Any]) -> bool:
    return ev.get("success") is False


def _pred_login_success(ev: dict[str, Any]) -> bool:
    return ev.get("success") is True


def _pred_new_payee(ev: dict[str, Any]) -> bool:
    cp = ev.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


OUT4 = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})

_RAW_FEATURE_DEFS: tuple[FeatureDef, ...] = (
    FeatureDef("f.agents_90m", "count_distinct", frozenset({"MFS_CASHOUT"}), "account_id", 90, True, "agent_id", "none", None, 0),
    FeatureDef("f.bills_20m", "count", frozenset({"BILL_PAY"}), "account_id", 20, False, None, "none", None, 0),
    FeatureDef("f.card_30m", "count", frozenset({"CARD_TXN"}), "card_id", 30, False, None, "none", None, 0),
    FeatureDef("f.card_cnt_5m", "count", frozenset({"CARD_TXN"}), "card_id", 5, False, None, "none", None, 0),
    FeatureDef("f.card_count_10m", "count", frozenset({"CARD_TXN"}), "card_id", 10, False, None, "none", None, 0),
    FeatureDef("f.card_max_120m", "max", frozenset({"CARD_TXN"}), "card_id", 120, True, "amount", "none", None, MISSING),
    FeatureDef("f.card_max_30m", "max", frozenset({"CARD_TXN"}), "card_id", 30, False, "amount", "none", None, MISSING),
    FeatureDef("f.card_txn_15m", "count", frozenset({"CARD_TXN"}), "card_id", 15, False, None, "none", None, 0),
    FeatureDef("f.cash_count_60m", "count", frozenset({"MFS_CASHOUT"}), "customer.id", 60, False, None, "none", None, 0),
    FeatureDef("f.cash_max_45m", "max", frozenset({"MFS_CASHOUT"}), "account_id", 45, False, "amount", "none", None, MISSING),
    FeatureDef("f.cashouts_10m", "count", frozenset({"MFS_CASHOUT"}), "account_id", 10, False, None, "none", None, 0),
    FeatureDef("f.cp_senders_30m", "count_distinct", frozenset({"TRANSFER"}), "counterparty.account_id", 30, True, "account_id", "none", None, 0),
    FeatureDef("f.cust_amt_60m", "sum", frozenset({"TRANSFER", "LOGIN"}), "customer.id", 60, False, "amount", "none", None, 0),
    FeatureDef("f.dev_big_60m", "count", frozenset({"TRANSFER", "MFS_CASHOUT"}), "device_id", 60, False, None, "amount_gte_10000", _pred_amount_gte_10000, 0),
    FeatureDef("f.dev_fail_30m", "count", frozenset({"LOGIN"}), "device_id", 30, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.dev_people_60m", "count_distinct", frozenset({"LOGIN", "TRANSFER"}), "device_id", 60, False, "customer.id", "none", None, 0),
    FeatureDef("f.devices_60m", "count_distinct", frozenset({"LOGIN"}), "customer.id", 60, False, "device_id", "none", None, 0),
    FeatureDef("f.failed_25m", "count", frozenset({"LOGIN"}), "customer.id", 25, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.failed_logins_20m", "count", frozenset({"LOGIN"}), "customer.id", 20, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.failed_logins_30m", "count", frozenset({"LOGIN"}), "customer.id", 30, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.failed_logins_45m", "count", frozenset({"LOGIN"}), "customer.id", 45, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.failed_logins_60m", "count", frozenset({"LOGIN"}), "customer.id", 60, False, None, "failed", _pred_login_failed, 0),
    FeatureDef("f.last_memo", "last", frozenset({"TRANSFER"}), "account_id", 0, False, "memo", "memo", None, MISSING),
    FeatureDef("f.last_out_memo", "last", frozenset({"TRANSFER", "MFS_CASHOUT"}), "account_id", 0, False, "memo", "memo", None, MISSING),
    FeatureDef("f.last_reset_method", "last", frozenset({"PASSWORD_RESET"}), "customer.id", 0, False, "method", "method", None, MISSING),
    FeatureDef("f.mins_since_device_change", "mins_since", frozenset({"DEVICE_CHANGE"}), "customer.id", 0, False, None, "none", None, MISSING),
    FeatureDef("f.mins_since_fail", "mins_since", frozenset({"LOGIN"}), "customer.id", 0, False, None, "failed", _pred_login_failed, MISSING),
    FeatureDef("f.mins_since_login", "mins_since", frozenset({"LOGIN"}), "customer.id", 0, False, None, "success", _pred_login_success, MISSING),
    FeatureDef("f.mins_since_out", "mins_since", OUT4, "account_id", 0, False, None, "none", None, MISSING),
    FeatureDef("f.mins_since_reset", "mins_since", frozenset({"PASSWORD_RESET"}), "customer.id", 0, False, None, "none", None, MISSING),
    FeatureDef("f.mins_since_sim_swap", "mins_since", frozenset({"SIM_SWAP"}), "customer.id", 0, False, None, "none", None, MISSING),
    FeatureDef("f.new_device", "last", frozenset({"DEVICE_CHANGE"}), "customer.id", 0, False, "new_device_id", "new_device_id", None, MISSING),
    FeatureDef("f.out_cnt_60m", "count", OUT4, "account_id", 60, False, None, "none", None, 0),
    FeatureDef("f.out_count_10m", "count", OUT4, "account_id", 10, False, None, "none", None, 0),
    FeatureDef("f.out_count_15m", "count", OUT4, "account_id", 15, False, None, "none", None, 0),
    FeatureDef("f.out_count_20m", "count", OUT4, "account_id", 20, False, None, "none", None, 0),
    FeatureDef("f.out_count_25m", "count", OUT4, "account_id", 25, False, None, "none", None, 0),
    FeatureDef("f.out_count_30m", "count", OUT4, "account_id", 30, False, None, "none", None, 0),
    FeatureDef("f.out_new_sum_90m", "sum", frozenset({"TRANSFER"}), "account_id", 90, False, "amount", "new_payee", _pred_new_payee, 0),
    FeatureDef("f.out_sum_30m_inc", "sum", OUT4, "account_id", 30, True, "amount", "none", None, 0),
    FeatureDef("f.out_sum_15m", "sum", OUT4, "account_id", 15, False, "amount", "none", None, 0),
    FeatureDef("f.out_sum_30m", "sum", OUT4, "account_id", 30, False, "amount", "none", None, 0),
    FeatureDef("f.out_sum_60m", "sum", OUT4, "account_id", 60, False, "amount", "none", None, 0),
    FeatureDef("f.out_sum_90m", "sum", OUT4, "account_id", 90, False, "amount", "none", None, 0),
    FeatureDef("f.payers_60m", "count_distinct", frozenset({"TRANSFER"}), "counterparty.account_id", 60, False, "account_id", "none", None, 0),
    FeatureDef("f.senders_15m", "count_distinct", frozenset({"TRANSFER"}), "counterparty.account_id", 15, True, "account_id", "none", None, 0),
    FeatureDef("f.senders_to_cp_60m", "count_distinct", frozenset({"TRANSFER"}), "counterparty.account_id", 60, True, "account_id", "none", None, 0),
    FeatureDef("f.small_card_10m", "count", frozenset({"CARD_TXN"}), "card_id", 10, False, None, "amount_lte_100", _pred_amount_lte_100, 0),
    FeatureDef("f.tr_max_60m", "max", frozenset({"TRANSFER"}), "account_id", 60, False, "amount", "none", None, MISSING),
)

FEATURE_SPECS: dict[str, FeatureDef] = {spec.name: spec for spec in _RAW_FEATURE_DEFS}
ALL_FEATURE_NAMES: frozenset[str] = frozenset(FEATURE_SPECS.keys())
ALL_KNOWN_KEYWORDS: frozenset[str] = VALID_EVENT_FIELDS | BUILTIN_FACTS | ALL_FEATURE_NAMES
ALL_GRADED_FACT_NAMES: frozenset[str] = BUILTIN_FACTS | ALL_FEATURE_NAMES

SEMANTIC_FEATURE_LOOKUP: dict[tuple[str, tuple[str, ...], str, int, bool, str, str], str] = {
    (
        spec.agg,
        tuple(sorted(spec.event_types)),
        spec.join_key,
        spec.window_minutes,
        spec.include_current,
        spec.filter_tag,
        spec.value_field or "none",
    ): spec.name
    for spec in _RAW_FEATURE_DEFS
}

SEMANTIC_FEATURE_LOOKUP_NO_VF: dict[tuple[str, tuple[str, ...], str, int, bool, str], str] = {
    (
        spec.agg,
        tuple(sorted(spec.event_types)),
        spec.join_key,
        spec.window_minutes,
        spec.include_current,
        spec.filter_tag,
    ): spec.name
    for spec in _RAW_FEATURE_DEFS
}


def resolve_feature_spec(
    agg: str,
    event_types: list[str] | tuple[str, ...],
    join_key: str,
    window_m: int,
    include_current: bool,
    filter_tag: str,
    slug: str,
    value_field: str | None = None,
) -> str:
    """Resolve a semantic feature descriptor to an exact official f.* keyword or unknown.<slug>."""
    norm_types = tuple(sorted(set(event_types)))
    if value_field is not None:
        key7 = (agg, norm_types, join_key, int(window_m), bool(include_current), filter_tag, value_field)
        if key7 in SEMANTIC_FEATURE_LOOKUP:
            return SEMANTIC_FEATURE_LOOKUP[key7]
    else:
        key6 = (agg, norm_types, join_key, int(window_m), bool(include_current), filter_tag)
        if key6 in SEMANTIC_FEATURE_LOOKUP_NO_VF:
            return SEMANTIC_FEATURE_LOOKUP_NO_VF[key6]
    safe_slug = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in (slug or "feature")).strip("_") or "feature"
    return f"unknown.{safe_slug}"


def compute_builtin_fact(
    name: str,
    event: dict[str, Any],
    *,
    available_balance: int | None = None,
    confirmed_fraud_payees: set[str] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> Any:
    """Compute one of the 8 official built-in facts for the current event."""
    ev_type = event.get("type")
    if name == "account.balance":
        if ev_type not in MONEY_OUT_TYPES or available_balance is None:
            return MISSING
        return available_balance

    if name == "txn.hour":
        if ev_type not in MONEY_OUT_TYPES:
            return MISSING
        try:
            return parse_ts(event["ts"]).hour
        except Exception:
            return MISSING

    if name == "txn.geo_is_home":
        if ev_type not in MONEY_OUT_TYPES:
            return MISSING
        geo = get_event_field(event, "event.geo")
        home_geo = get_nested(event, "customer.home_geo")
        if geo is MISSING or not isinstance(geo, str) or home_geo is MISSING or not isinstance(home_geo, str):
            return MISSING
        return geo == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        if ev_type not in MONEY_OUT_TYPES:
            return MISSING
        amt = event.get("amount")
        avg = get_nested(event, "customer.avg_monthly_out")
        if not _is_strict_int(amt) or avg is MISSING or not _is_strict_int(avg):
            return MISSING
        return (amt * 100) // max(1, avg)

    if name == "counterparty.is_new":
        if ev_type != "TRANSFER":
            return MISSING
        cp = event.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return MISSING
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        if ev_type != "TRANSFER":
            return MISSING
        cp = event.get("counterparty")
        if not isinstance(cp, dict):
            return MISSING
        first_seen = cp.get("first_seen")
        if not isinstance(first_seen, str):
            return MISSING
        try:
            ev_date = parse_ts(event["ts"]).date()
            fs_date = date.fromisoformat(first_seen)
            return (ev_date - fs_date).days
        except Exception:
            return MISSING

    if name == "counterparty.confirmed_fraud":
        if ev_type != "TRANSFER":
            return MISSING
        cp_acct = get_nested(event, "counterparty.account_id")
        if cp_acct is MISSING:
            return MISSING
        return confirmed_fraud_payees is not None and cp_acct in confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if ev_type != "TRANSFER":
            return MISSING
        cust_id = get_nested(event, "customer.id")
        cp_acct = get_nested(event, "counterparty.account_id")
        if cust_id is MISSING or cp_acct is MISSING or not history:
            return MISSING
        try:
            cur_ts = parse_ts(event["ts"])
        except Exception:
            return MISSING
        for past in reversed(history):
            if past.get("type") != "BENEFICIARY_ADD":
                continue
            p_cust = get_nested(past, "customer.id")
            p_ben = get_nested(past, "beneficiary.account_id")
            if type(p_cust) is not type(cust_id) or p_cust != cust_id:
                continue
            if type(p_ben) is not type(cp_acct) or p_ben != cp_acct:
                continue
            try:
                past_ts = past.get("_parsed_ts") or parse_ts(past["ts"])
            except Exception:
                continue
            diff_sec = int((cur_ts - past_ts).total_seconds())
            return diff_sec // 60
        return MISSING

    return MISSING


def compute_feature(name: str, event: dict[str, Any], history: list[dict[str, Any]]) -> Any:
    """Compute one of the 49 official f.* features using seq-ordered session history."""
    spec = FEATURE_SPECS.get(name)
    if spec is None:
        return MISSING

    key_path = _join_key_path(spec.join_key)
    key_kw = f"event.{key_path}"
    cur_key = get_event_field(event, key_kw)
    if cur_key is MISSING:
        return MISSING

    try:
        cur_ts = parse_ts(event["ts"])
    except Exception:
        return MISSING

    if spec.agg == "last":
        # Latest earlier matching event on key; if its target field is missing/null, result is MISSING.
        for past in reversed(history):
            if past.get("type") not in spec.event_types:
                continue
            past_key = get_event_field(past, key_kw)
            if past_key is MISSING or type(past_key) is not type(cur_key) or past_key != cur_key:
                continue
            if spec.predicate is not None and not spec.predicate(past):
                continue
            assert spec.value_field is not None
            return get_event_field(past, f"event.{spec.value_field}")
        return spec.default_if_empty

    if spec.agg == "mins_since":
        for past in reversed(history):
            if past.get("type") not in spec.event_types:
                continue
            past_key = get_event_field(past, key_kw)
            if past_key is MISSING or type(past_key) is not type(cur_key) or past_key != cur_key:
                continue
            if spec.predicate is not None and not spec.predicate(past):
                continue
            try:
                past_ts = past.get("_parsed_ts") or parse_ts(past["ts"])
            except Exception:
                continue
            return int((cur_ts - past_ts).total_seconds()) // 60
        return spec.default_if_empty

    window_start = cur_ts - timedelta(minutes=spec.window_minutes)
    candidates: list[dict[str, Any]] = []
    # History is strictly ordered by seq (and thus non-decreasing ts); walk backwards until below window.
    for past in reversed(history):
        past_ts = past.get("_parsed_ts")
        if past_ts is None:
            past_ts = parse_ts(past["ts"])
        if past_ts < window_start:
            break
        if past_ts > cur_ts:
            continue
        if past.get("type") not in spec.event_types:
            continue
        past_key = get_event_field(past, key_kw)
        if past_key is MISSING or (type(past_key) is not type(cur_key)) or past_key != cur_key:
            continue
        if spec.predicate is not None and not spec.predicate(past):
            continue
        candidates.append(past)

    if spec.include_current:
        if event.get("type") in spec.event_types and (spec.predicate is None or spec.predicate(event)):
            candidates.append(event)

    if spec.agg == "count":
        return len(candidates)

    if spec.agg == "sum":
        total = 0
        assert spec.value_field is not None
        val_kw = f"event.{spec.value_field}"
        for ev in candidates:
            val = get_event_field(ev, val_kw)
            if _is_strict_int(val):
                total += val
        return total

    if spec.agg == "max":
        best: int | None = None
        assert spec.value_field is not None
        val_kw = f"event.{spec.value_field}"
        for ev in candidates:
            val = get_event_field(ev, val_kw)
            if _is_strict_int(val):
                if best is None or val > best:
                    best = val
        return best if best is not None else spec.default_if_empty

    if spec.agg == "count_distinct":
        seen: set[tuple[type, Any]] = set()
        assert spec.value_field is not None
        val_kw = f"event.{spec.value_field}"
        for ev in candidates:
            val = get_event_field(ev, val_kw)
            if val is not MISSING:
                try:
                    seen.add((type(val), val))
                except TypeError:
                    pass
        return len(seen)

    return MISSING


def compute_fact(
    name: str,
    event: dict[str, Any],
    *,
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[dict[str, Any]],
) -> Any:
    """Resolve any fact keyword (event.*, built-in, or f.*) or return MISSING."""
    if name.startswith("event."):
        return get_event_field(event, name)
    if name in BUILTIN_FACTS:
        return compute_builtin_fact(
            name,
            event,
            available_balance=available_balance,
            confirmed_fraud_payees=confirmed_fraud_payees,
            history=history,
        )
    if name in FEATURE_SPECS:
        return compute_feature(name, event, history)
    return MISSING
