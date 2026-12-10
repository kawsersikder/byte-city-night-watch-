"""Hybrid Natural-Language Rule Compiler: SHA-256 cache, recursive-descent parser, multi-provider LLM, and <2ms verifier."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from typing import Any

import httpx

from app.features import (
    ALL_KNOWN_KEYWORDS,
    BUILTIN_FACTS,
    FEATURE_SPECS,
    VALID_EVENT_FIELDS,
    resolve_feature_spec,
)

MAX_AST_DEPTH = 5


class CompilationFailedError(Exception):
    """Raised when a ruleset cannot be compiled into valid executable rules."""


# ---------------------------------------------------------------------------
# Quote masking helpers (preserve Bangla / UTF-8 / exact spacing & case)
# ---------------------------------------------------------------------------

_QUOTE_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


def _mask_quotes(text: str) -> tuple[str, list[str]]:
    quotes: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        idx = len(quotes)
        quotes.append(raw)
        return f"__Q{idx}__"

    masked = _QUOTE_RE.sub(_repl, text)
    return masked, quotes


def _unmask_quote(token: str, quotes: list[str]) -> str | None:
    m = re.fullmatch(r"__Q(\d+)__", token.strip())
    if not m:
        return None
    idx = int(m.group(1))
    if 0 <= idx < len(quotes):
        return quotes[idx]
    return None


def _extract_masked_quotes(segment: str, quotes: list[str]) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"__Q(\d+)__", segment):
        idx = int(m.group(1))
        if 0 <= idx < len(quotes):
            out.append(quotes[idx])
    return out


# ---------------------------------------------------------------------------
# Outcome + Stop Deterministic Parser (§1.7 & §2)
# ---------------------------------------------------------------------------

_REASON_MAP: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\baccount\s+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bmule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bsocial\s+engineering\s+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bcard\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bdormant\s+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bno\s+fraud\s+reason\b", re.I), "NONE"),
]

_DECISION_PHRASE_RE = re.compile(
    r"\b(?P<dec>approv\w*|holding|hold|held|declin\w*)\s+"
    r"(?:(?:it|the\s+transfer|the\s+transaction|this\s+event|this\s+payment)\s+)?"
    r"(?:for\s+the\s+analysts\s*)?"
    r"(?:,\s*)?"
    r"(?:(?:as\s+(?:an?\s+)?(?:account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|dormant\s+reactivation))|"
    r"(?:with\s+no\s+fraud\s+reason))",
    re.I,
)

_FALLBACK_DECISION_RE = re.compile(
    r"(?<!all of these )(?<!both of these )(?<!things )\b(?P<dec>approv\w*|declin\w*|holding|held|hold)\b(?!\s*:)",
    re.I,
)

_STOP_TRUE_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|without)\s+check(?:ing)?\s+any\s+further\s+rules\b",
    re.I,
)
_STOP_FALSE_RE = re.compile(
    r"\bkeep\s+checking\s+the\s+rest(?:\s+of\s+the\s+rules)?\b",
    re.I,
)
_FREEZE_TRUE_RE = re.compile(
    r"\bfreez\w*\s+(?:the|their)\s+account\b"
    r"|\b(?:the|their)\s+account\s+(?:(?:should|must|will)\s+be\s+|is\s+|gets?\s+|be\s+|being\s+)?frozen\b",
    re.I,
)
_FREEZE_NEG_RE = re.compile(r"\b(?:don['’]?t|do\s+not|never)\s+freez\w*\b", re.I)


def _norm_decision_word(word: str) -> str:
    w = word.lower()
    if w.startswith("approv"):
        return "APPROVE"
    if w.startswith("declin"):
        return "DECLINE"
    return "HOLD"


def parse_outcome_and_stop(text: str) -> tuple[dict[str, Any], bool] | None:
    """Deterministically extract {decision, reason, freeze} and stop flag from quote-masked rule text."""
    masked, _ = _mask_quotes(text)

    dec_match = _DECISION_PHRASE_RE.search(masked)
    if dec_match:
        decision = _norm_decision_word(dec_match.group("dec"))
    else:
        fb = _FALLBACK_DECISION_RE.search(masked)
        if not fb:
            return None
        decision = _norm_decision_word(fb.group("dec"))

    reason: str | None = None
    for pat, code in _REASON_MAP:
        if pat.search(masked):
            reason = code
            break
    if reason is None:
        return None

    freeze = False
    if decision == "DECLINE" and _FREEZE_TRUE_RE.search(masked) and not _FREEZE_NEG_RE.search(masked):
        freeze = True

    if _STOP_TRUE_RE.search(masked):
        stop = True
    elif _STOP_FALSE_RE.search(masked):
        stop = False
    elif "further rules" in masked.lower():
        stop = True
    elif "checking the rest" in masked.lower():
        stop = False
    else:
        return None

    return {"decision": decision, "reason": reason, "freeze": freeze}, stop


# ---------------------------------------------------------------------------
# Isolate pure condition text by stripping outcome + stop clauses
# ---------------------------------------------------------------------------

_TRAILING_STOP_SENT_RE = re.compile(
    r"(?:[.;,]\s*)?"
    r"(?:(?:once\s+that\s+matches|when\s+that\s+happens|if\s+so|after\s+that|afterwards|then)\s*,?\s*)?"
    r"(?:and\s+)?"
    r"(?:(?:don['’]?t|do\s+not|without)\s+check(?:ing)?\s+any\s+further\s+rules|keep\s+checking\s+the\s+rest(?:\s+of\s+the\s+rules)?)"
    r"(?:\s+(?:after\s+that|afterwards))?\.?\s*$",
    re.I,
)

_TRAILING_CASE_RE = re.compile(
    r"(?:,\s*and\s+in\s+that\s+case\b.*$|"
    r"(?:,\s*with|\s+and|,?\s*and)?\s+(?:the|their)\s+account\s+(?:(?:should|must|will)\s+be\s+|is\s+|gets?\s+|be\s+|being\s+)?frozen\b.*$|"
    r",\s*and\s+freez\w*\s+(?:the|their)\s+account.*$)",
    re.I,
)

_LEADING_CONNECTOR_RE = re.compile(
    r"^\s*(?:if|when|whenever|provided\s+that)\s+",
    re.I,
)

_LEADING_OUTCOME_SPLIT_RE = re.compile(
    r"^.*?\b(?:if|when|whenever|provided\s+that)\s+(?P<rest>.+)$",
    re.I | re.S,
)


def _strip_outcome_clause(text: str) -> str:
    """Remove outcome/stop clauses (start, end, multi-sentence, or split) to isolate pure condition."""
    masked, quotes = _mask_quotes(text.strip())

    # Remove trailing stop sentence(s) (may occur after a period or semicolon)
    s = _TRAILING_STOP_SENT_RE.sub("", masked).strip()
    s = _TRAILING_STOP_SENT_RE.sub("", s).strip()

    # Locate the outcome decision phrase in masked text
    dec_m = _DECISION_PHRASE_RE.search(s)
    if dec_m is not None:
        prefix = s[:dec_m.start()].strip()
        # Outcome-first (either nothing or a tiny intro like "It should be" / "The transfer is" before outcome)
        if not prefix or re.fullmatch(
            r"(?:then\s+)?(?:(?:it|the\s+transfer|the\s+payment|this\s+event)\s+(?:(?:should|must|will|is\s+to)\s+be|is|gets))",
            prefix,
            re.I,
        ):
            after_dec = s[dec_m.start():]
            m_cond = _LEADING_OUTCOME_SPLIT_RE.search(after_dec)
            if m_cond:
                s = m_cond.group("rest").strip()
                s = _TRAILING_CASE_RE.sub("", s).strip()
        else:
            # Condition-first: cut at start of outcome phrase (including optional "then" / "it should/must be" / "the transfer is")
            cut = dec_m.start()
            pre = s[:cut]
            pre = re.sub(
                r"(?:\s*[,;:.]\s*|\s+)(?:then\s+)?(?:(?:it|the\s+transfer|the\s+payment|this\s+event)\s+(?:(?:should|must|will|is\s+to)\s+be|is|gets)\s+)?$",
                "",
                pre,
                flags=re.I,
            )
            s = pre.strip()

    # Strip leading "If / When / Whenever / Provided that" and trailing punctuation
    s = _LEADING_CONNECTOR_RE.sub("", s).strip()
    s = _TRAILING_CASE_RE.sub("", s).strip()
    s = s.rstrip(".,;: ").strip()

    # Restore masked quotes so caller can re-mask cleanly
    def _restore(m: re.Match[str]) -> str:
        val = quotes[int(m.group(1))].replace("\\", "\\\\").replace('"', '\\"')
        return f'"{val}"'

    return re.sub(r"__Q(\d+)__", _restore, s)


# ---------------------------------------------------------------------------
# AST validation & 10-point <2ms deterministic verifier
# ---------------------------------------------------------------------------

_ALLOWED_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"})
_BARE_INT_RE = re.compile(r"(?<![A-Za-z0-9_])(-?\d+)(?![A-Za-z0-9_])")
_AGE_BAND_RE = re.compile(r"\b(?:18-25|26-35|36-45|46-59|60\+|aged\s+60\s+or\s+more|age\s+band\s+is\s+60\s+or\s+more)\b", re.I)
_WINDOW_PHRASE_RE = re.compile(
    r"\b(?:in|during|over|within)\s+(?:the\s+)?(?:preceding\s+|previous\s+|past\s+|last\s+)?(\d+)\s+minutes?\b|\blast\s+(\d+)\s+minutes?\b|\b(\d+)\s+minutes?\s+(?:ago|before)\b",
    re.I,
)
_FILTER_THRESHOLD_RE = re.compile(
    r"\bamount\s+(?:was\s+|is\s+)?(?:at\s+least\s+|of\s+)(10000)\b|\b(?:at\s+most|no\s+more\s+than)\s+(100)\s+taka\b",
    re.I,
)


def validate_ast_structure(node: Any, depth: int = 1) -> list[str]:
    """Validate condition AST structure, node exclusivity, depth <= 5, and scalar types."""
    errors: list[str] = []
    if depth > MAX_AST_DEPTH:
        errors.append(f"Condition nesting depth {depth} exceeds {MAX_AST_DEPTH}.")
        return errors
    if not isinstance(node, dict):
        errors.append("Condition node must be a dict.")
        return errors

    keys = [k for k in ("all", "any", "not", "fact") if k in node]
    if len(keys) != 1:
        errors.append(f"Condition node must have exactly one kind, got {list(node.keys())}.")
        return errors

    kind = keys[0]
    if kind in ("all", "any"):
        children = node[kind]
        if not isinstance(children, list):
            errors.append(f"'{kind}' must map to a list.")
            return errors
        for ch in children:
            errors.extend(validate_ast_structure(ch, depth + 1))
    elif kind == "not":
        errors.extend(validate_ast_structure(node["not"], depth + 1))
    elif kind == "fact":
        fact = node.get("fact")
        op = node.get("op")
        if not isinstance(fact, str) or not fact:
            errors.append("Leaf 'fact' must be a non-empty string.")
        elif not (fact in ALL_KNOWN_KEYWORDS or fact.startswith("unknown.")):
            errors.append(f"Unknown keyword '{fact}' (must be in Keyword Table or unknown.*).")
        if op not in _ALLOWED_OPS:
            errors.append(f"Invalid operator '{op}'.")
        val = node.get("value")
        if op in ("gt", "gte", "lt", "lte"):
            if isinstance(val, bool) or not isinstance(val, int):
                errors.append(f"Numeric operator '{op}' requires strict int value, got {type(val).__name__}.")
        elif op in ("in", "not_in"):
            if not isinstance(val, list):
                errors.append(f"List operator '{op}' requires list value.")
        elif op == "contains_any":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                errors.append("contains_any requires list of strings.")
    return errors


def _collect_ast_stats(node: Any, stats: dict[str, Any]) -> None:
    if not isinstance(node, dict):
        return
    if "all" in node:
        stats["has_empty_all"] = stats["has_empty_all"] or (len(node["all"]) == 0)
        for ch in node["all"]:
            _collect_ast_stats(ch, stats)
    elif "any" in node:
        stats["has_empty_any"] = stats["has_empty_any"] or (len(node["any"]) == 0)
        for ch in node["any"]:
            _collect_ast_stats(ch, stats)
    elif "not" in node:
        stats["has_not"] = True
        stats["not_count"] += 1
        _collect_ast_stats(node["not"], stats)
    elif "fact" in node:
        op = node.get("op")
        val = node.get("value")
        fact = node.get("fact")
        stats["ops"].append(op)
        stats["facts"].append(fact)
        if op in ("in", "not_in", "contains_any") and val == []:
            stats["has_empty_list_op"] = True
        if isinstance(val, str):
            stats["strings"].append(val)
        elif isinstance(val, int) and not isinstance(val, bool):
            stats["numbers"].append(val)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    stats["strings"].append(item)
                elif isinstance(item, int) and not isinstance(item, bool):
                    stats["numbers"].append(item)


def verify_compiled_rule(text: str, compiled: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Run <2ms deterministic verification checks. Returns (hard_errors, soft_warnings)."""
    hard: list[str] = []
    soft: list[str] = []

    when = compiled.get("when")
    hard.extend(validate_ast_structure(when))

    stats: dict[str, Any] = {
        "strings": [],
        "numbers": [],
        "ops": [],
        "facts": [],
        "has_not": False,
        "not_count": 0,
        "has_empty_all": False,
        "has_empty_any": False,
        "has_empty_list_op": False,
    }
    _collect_ast_stats(when, stats)

    masked, quotes = _mask_quotes(text)
    low = masked.lower()

    # Check 3: every quoted literal in text appears in AST leaf string values
    ast_strs = list(stats["strings"])
    for q in quotes:
        if q in ast_strs:
            ast_strs.remove(q)
        else:
            hard.append(f"Quoted literal {q!r} missing or modified in AST.")

    # Check 4: bare numbers in condition text consumed
    cond_raw = _strip_outcome_clause(text)
    cond_masked, _ = _mask_quotes(cond_raw)
    cond_clean = _AGE_BAND_RE.sub(" ", cond_masked)
    cond_clean = _FILTER_THRESHOLD_RE.sub(" ", cond_clean)
    window_nums: set[int] = set()
    for m in _WINDOW_PHRASE_RE.finditer(cond_clean):
        for g in m.groups():
            if g is not None:
                window_nums.add(int(g))
    allowed_nums = set(stats["numbers"]) | window_nums
    if "f.dev_big_60m" in stats["facts"]:
        allowed_nums.add(10000)
    if "f.small_card_10m" in stats["facts"]:
        allowed_nums.add(100)
    for m in _BARE_INT_RE.finditer(cond_clean):
        num = int(m.group(1))
        if num not in allowed_nums:
            after = cond_clean[m.end():m.end() + 12].lower()
            if "things" in after:
                continue
            hard.append(f"Number {num} in text not reflected in AST or feature window.")

    # Check 5: outcome check
    expected_outcome = parse_outcome_and_stop(text)
    if expected_outcome is not None:
        exp_then, exp_stop = expected_outcome
        if compiled.get("then") != exp_then or compiled.get("stop") != exp_stop:
            hard.append(f"Outcome mismatch: expected {exp_then}, stop={exp_stop}.")

    # Check 6: cue census (on isolated condition text — exact counts + inc-binding)
    cond_low = cond_masked.lower()
    neq_cues = len(re.findall(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\b", cond_low))
    if neq_cues > sum(1 for o in stats["ops"] if o == "neq"):
        hard.append("Text uses 'is not equal to'/'is something other than' -> requires op='neq'.")
    not_cues = len(re.findall(r"\bit\s+is\s+not\s+the\s+case\s+that\b", cond_low))
    if not_cues != stats["not_count"]:
        hard.append(f"Expected {not_cues} 'not' node(s) for 'it is not the case that', got {stats['not_count']}.")
    if "is none of" in cond_low and "not_in" not in stats["ops"]:
        hard.append("Text uses 'is none of' -> requires op='not_in'.")
    if "is one of" in cond_low and "in" not in stats["ops"]:
        hard.append("Text uses 'is one of' -> requires op='in'.")
    if "is missing or null" in cond_low and "is_missing" not in stats["ops"]:
        hard.append("Text uses 'is missing or null' -> requires op='is_missing'.")
    if "contains any of" in cond_low and "contains_any" not in stats["ops"]:
        hard.append("Text uses 'contains any of these' -> requires op='contains_any'.")

    has_pos_inc = bool(
        re.search(
            r"including\s+(?:this|the\s+current)|with\s+(?:this|the\s+current)\s+(?:event|payment|transfer)\s+(?:included|counted(?:\s+(?:as\s+well|too))?)|"
            r"\b(?:this|the\s+current)\s+(?:event|payment|transfer|card\s+payment|mfs\s+cash-out)\s+(?:included|(?:also\s+)?(?:counted(?:\s+(?:as\s+well|too))?|count(?:s|ing))|(?:and|or)\s+(?:the\s+|the\s+account['’]?s\s+)?earlier\b)|"
            r"counting\s+(?:this|the\s+current)\s+(?:event|payment|transfer|one)(?:\s+if\s+it\b)?|"
            r"(?:where\s+the\s+|with\s+the\s+)?current\s+event\s+(?:also\s+)?count(?:s|ing)|"
            r"counting\s+this\s+transfer\s+too",
            cond_low,
        )
    )
    has_neg_inc = bool(
        re.search(
            r"\bnot\s+including\b|\bnot\s+counting\b|\bwithout\s+counting\b|\bnot\s+counted\b|\bexcluding\b|\bdoes\s+not\s+count\b|\bnot\s+count\b",
            cond_low,
        )
    )
    if has_pos_inc and not has_neg_inc:
        if any(f in stats["facts"] for f in ("f.out_sum_30m", "f.payers_60m", "f.card_max_30m")):
            hard.append("Positive include-current cue matched non-inclusive feature variant.")

    # Check 7: empty list / group cues
    if "empty list of values" in cond_low and not stats["has_empty_list_op"]:
        hard.append("Text specifies empty list of values -> requires [] operand.")
    if "all of an empty list of conditions" in cond_low and not stats["has_empty_all"]:
        hard.append("Text specifies empty 'all' group -> requires {'all': []}.")
    if ("any of an empty list of conditions" in cond_low or "any one of an empty list of conditions" in cond_low) and not stats["has_empty_any"]:
        hard.append("Text specifies empty 'any' group -> requires {'any': []}.")

    # Check 8 (SOFT): boundary cues
    if ("or more" in cond_low or "at least" in cond_low) and not any(op == "gte" for op in stats["ops"]):
        if not _AGE_BAND_RE.search(cond_low):
            soft.append("Boundary 'or more'/'at least' present without gte leaf.")
    if ("or less" in cond_low or "no more than" in cond_low) and not any(op == "lte" for op in stats["ops"]):
        soft.append("Boundary 'or less'/'no more than' present without lte leaf.")

    return hard, soft


# ---------------------------------------------------------------------------
# Deterministic Recursive-Descent + Semantic Feature Parser
# ---------------------------------------------------------------------------

_ENUM_RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
_ENUM_SEGMENTS = {
    "student": "STUDENT",
    "students": "STUDENT",
    "student customer": "STUDENT",
    "student customers": "STUDENT",
    "salaried": "SALARIED",
    "salaried customer": "SALARIED",
    "salaried customers": "SALARIED",
    "business": "BUSINESS",
    "business customer": "BUSINESS",
    "business customers": "BUSINESS",
    "elderly": "ELDERLY",
    "elderly customer": "ELDERLY",
    "elderly customers": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat families": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
    "general customer": "GENERAL",
    "general customers": "GENERAL",
}
_ENUM_ENTRY_MODES = {"ONLINE", "POS"}
_ENUM_VERDICTS = {"FRAUD", "LEGIT"}
_ENUM_EVENT_TYPES = {
    "login": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}


def _parse_value_token(raw: str, quotes: list[str], *, expect_fact: str = "") -> Any:
    s = raw.strip().rstrip(".,;")
    m_num = re.fullmatch(r"the\s+number\s+(-?\d+)", s, re.I)
    if m_num:
        return int(m_num.group(1))
    m_str = re.fullmatch(r"the\s+string\s+(__Q\d+__)", s, re.I)
    if m_str:
        q = _unmask_quote(m_str.group(1), quotes)
        if q is not None:
            return q

    q = _unmask_quote(s, quotes)
    if q is not None:
        return q

    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None

    m_int = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|times?|days?))?", s, re.I)
    if m_int:
        return int(m_int.group(1))

    # Strip leading article "a " / "an " for enum values like "a transfer", "a student"
    low_clean = re.sub(r"^(?:a|an)\s+", "", low).strip()
    if expect_fact == "event.type" and low_clean in _ENUM_EVENT_TYPES:
        return _ENUM_EVENT_TYPES[low_clean]
    if low_clean in _ENUM_SEGMENTS:
        return _ENUM_SEGMENTS[low_clean]
    upper = low_clean.upper()
    if upper in _ENUM_RAILS or upper in _ENUM_ENTRY_MODES or upper in _ENUM_VERDICTS:
        return upper
    if expect_fact == "event.customer.age_band":
        m_age = re.search(r"\b(18-25|26-35|36-45|46-59|60\+)\b", s)
        if m_age:
            return m_age.group(1)
        if re.search(r"\b60\s+or\s+more\b", low):
            return "60+"
    if low_clean in _ENUM_EVENT_TYPES:
        return _ENUM_EVENT_TYPES[low_clean]
    return s


def _parse_value_list(raw: str, quotes: list[str], *, expect_fact: str = "") -> list[Any]:
    s = raw.strip().rstrip(".,;")
    if re.search(r"empty\s+list\s+of\s+values", s, re.I):
        return []
    s = re.sub(r"^(?:these\s*:|:)\s*", "", s, flags=re.I).strip()
    # Split on commas and ", and" / ", or" / " and " / " or " outside quotes (masked as __Q\d+__)
    chunks = re.split(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", s, flags=re.I)
    return [_parse_value_token(p, quotes, expect_fact=expect_fact) for p in chunks if p.strip()]


def _extract_feature_from_phrase(low: str) -> str | None:
    """Match natural-English feature phrasing to exact Keyword Table f.* or unknown.*."""
    has_explicit_win = bool(
        re.search(
            r"\b(?:in|during|over|within)\s+(?:the\s+)?(?:preceding\s+|previous\s+|past\s+|last\s+)?\d+\s+minutes?\b|\blast\s+\d+\s+minutes?\b",
            low,
        )
    )
    is_before_cmp = bool(
        re.search(
            r"(?:(?:more|less)\s+than|at\s+least|no\s+more\s+than)\s+-?\d+\s+minutes?\s+(?:ago|before\s+this\b)|"
            r"-?\d+\s+minutes?\s+(?:ago|before\s+this\s+\w+)\s+or\s+(?:more|less)\b",
            low,
        )
    )
    has_window = has_explicit_win or (not is_before_cmp and bool(re.search(r"\b\d+\s+minutes?\s+before\b", low)))

    # 1. Minutes-since / latest-event patterns (when NOT a windowed count/sum/max)
    if not has_window:
        has_time_cue = bool(re.search(r"\b(?:ago|since|minutes?|mins?)\b", low))
        has_recency_cue = bool(re.search(r"\b(?:latest|last|earlier|previous|most\s+recent)\b", low))
        if "sim" in low and "swap" in low and has_time_cue:
            return resolve_feature_spec("mins_since", ["SIM_SWAP"], "customer.id", 0, False, "none", "mins_since_sim_swap")
        if "device change" in low:
            if has_time_cue:
                return resolve_feature_spec("mins_since", ["DEVICE_CHANGE"], "customer.id", 0, False, "none", "mins_since_device_change")
            if has_recency_cue and ("new device" in low or "moved to" in low):
                return resolve_feature_spec("last", ["DEVICE_CHANGE"], "customer.id", 0, False, "new_device_id", "new_device", value_field="new_device_id")
            return None
        if ("changed device" in low or "change device" in low or ("moved" in low and "new device" in low)) and has_time_cue:
            return resolve_feature_spec("mins_since", ["DEVICE_CHANGE"], "customer.id", 0, False, "none", "mins_since_device_change")
        if ("new device" in low or "moved to" in low) and has_recency_cue and "device" in low:
            return resolve_feature_spec("last", ["DEVICE_CHANGE"], "customer.id", 0, False, "new_device_id", "new_device", value_field="new_device_id")
        if "password reset" in low or ("reset" in low and "password" in low):
            if has_time_cue:
                return resolve_feature_spec("mins_since", ["PASSWORD_RESET"], "customer.id", 0, False, "none", "mins_since_reset")
            if ("method" in low or "how" in low) and has_recency_cue:
                return resolve_feature_spec("last", ["PASSWORD_RESET"], "customer.id", 0, False, "method", "last_reset_method", value_field="method")
            return None
        if ("beneficiary" in low or "added this payee" in low or "saved this payee" in low) and has_time_cue:
            return "counterparty.mins_since_beneficiary_add"
        if ("memo" in low or "free text" in low) and has_recency_cue:
            if "mfs cash-out" in low or "cash-out" in low or "outgoing" in low:
                return resolve_feature_spec("last", ["TRANSFER", "MFS_CASHOUT"], "account_id", 0, False, "memo", "last_out_memo", value_field="memo")
            if "transfer" in low:
                return resolve_feature_spec("last", ["TRANSFER"], "account_id", 0, False, "memo", "last_memo", value_field="memo")
        if has_time_cue:
            if ("failed" in low or "unsuccessful" in low) and ("log" in low):
                return resolve_feature_spec("mins_since", ["LOGIN"], "customer.id", 0, False, "failed", "mins_since_fail")
            if ("successful" in low or "success" in low or "succeeded" in low) and ("log" in low):
                return resolve_feature_spec("mins_since", ["LOGIN"], "customer.id", 0, False, "success", "mins_since_login")
            if "outgoing payment" in low or ("transfer" in low and "bill payment" in low):
                return resolve_feature_spec("mins_since", ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"], "account_id", 0, False, "none", "mins_since_out")
        return None

    # 2. Windowed features: extract window in minutes
    m_win = re.search(
        r"\b(?:in|during|over|within)\s+(?:the\s+)?(?:preceding\s+|previous\s+|past\s+|last\s+)?(\d+)\s+minutes?\b|\blast\s+(\d+)\s+minutes?\b|\b(\d+)\s+minutes?\s+before\b",
        low,
    )
    if not m_win:
        return None
    win = int(m_win.group(1) or m_win.group(2) or m_win.group(3))

    # Include-current detection (negation ALWAYS wins)
    inc = bool(
        re.search(
            r"including\s+(?:this|the\s+current)|with\s+(?:this|the\s+current)\s+(?:event|payment|transfer)\s+(?:included|counted(?:\s+(?:as\s+well|too))?)|"
            r"\b(?:this|the\s+current)\s+(?:event|payment|transfer|card\s+payment|mfs\s+cash-out)\s+(?:included|(?:also\s+)?(?:counted(?:\s+(?:as\s+well|too))?|count(?:s|ing))|(?:and|or)\s+(?:the\s+|the\s+account['’]?s\s+)?earlier\b)|"
            r"counting\s+(?:this|the\s+current)\s+(?:event|payment|transfer|one)(?:\s+if\s+it\b)?|"
            r"(?:where\s+the\s+|with\s+the\s+)?current\s+event\s+(?:also\s+)?count(?:s|ing)|"
            r"\balso\s+(?:counted|count(?:s|ing))\b|\btoo\b|\bas\s+well\b",
            low,
        )
    )
    if re.search(r"\bnot\s+including\b|\bnot\s+counting\b|\bwithout\s+counting\b|\bnot\s+counted\b|\bexcluding\b|\bdoes\s+not\s+count\b|\bnot\s+count\b", low):
        inc = False

    is_sum = bool(re.search(r"\btotals?\b|\btotalled\b|\bsum\b|\badds?\s+up\b|\bcomes?\s+to\b", low))
    is_max = bool(re.search(r"\blargest\b|\bbiggest\b|\bmax\b|\bmaximum\b", low))

    # 2.0 Outgoing 4-type sum or count (check BEFORE individual payment types!)
    if "outgoing payment" in low or ("transfer" in low and "mfs cash-out" in low and "card payment" in low and "bill payment" in low):
        if is_sum:
            return resolve_feature_spec("sum", ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"], "account_id", win, inc, "none", f"sum_amount_{win}m_exc_account_out4", value_field="amount")
        return resolve_feature_spec("count", ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"], "account_id", win, inc, "none", f"out_count_{win}m")

    # 2.1 Distinct MFS agents
    if "agent" in low and ("different" in low or "distinct" in low):
        return resolve_feature_spec("count_distinct", ["MFS_CASHOUT"], "account_id", win, inc, "none", f"agents_{win}m", value_field="agent_id")

    # 2.2 Bill payments
    if "bill payment" in low and "transfer" not in low:
        if is_sum:
            return f"unknown.bill_sum_{win}m"
        return resolve_feature_spec("count", ["BILL_PAY"], "account_id", win, inc, "none", f"bills_{win}m")

    # 2.3 Card payments (max, small <= 100, count)
    if "card payment" in low or "card transaction" in low or ("same card" in low and "card" in low):
        if is_max:
            return resolve_feature_spec("max", ["CARD_TXN"], "card_id", win, inc, "none", f"card_max_{win}m", value_field="amount")
        if is_sum:
            return f"unknown.card_sum_{win}m"
        if "at most 100" in low or "no more than 100" in low or "100 taka or less" in low or "small" in low:
            return resolve_feature_spec("count", ["CARD_TXN"], "card_id", win, inc, "amount_lte_100", f"small_card_{win}m")
        return resolve_feature_spec("count", ["CARD_TXN"], "card_id", win, inc, "none", f"card_{win}m")

    # 2.4 Device big transfers/cashouts >= 10000 (check BEFORE single MFS cash-out!)
    if ("same device" in low or "this device" in low) and "10000" in low and ("transfer" in low or "cash-out" in low):
        return resolve_feature_spec("count", ["TRANSFER", "MFS_CASHOUT"], "device_id", win, inc, "amount_gte_10000", f"dev_big_{win}m")

    # 2.5 MFS cash-outs (max, account count, customer count) — explicit account key beats narrative customer
    if ("mfs cash-out" in low or "cash-out" in low or "cashout" in low) and "transfer" not in low:
        if is_max:
            return resolve_feature_spec("max", ["MFS_CASHOUT"], "account_id", win, inc, "none", f"cash_max_{win}m", value_field="amount")
        if is_sum:
            return f"unknown.cash_sum_{win}m"
        if "same account" in low or "this account" in low or "from the account" in low or "of the account" in low or "account's" in low or "account’s" in low or "the account made" in low:
            join = "account_id"
        elif "same customer" in low or "this customer" in low or "the customer" in low or "by the customer" in low:
            join = "customer.id"
        else:
            join = "account_id"
        return resolve_feature_spec("count", ["MFS_CASHOUT"], join, win, inc, "none", f"cash_{join}_{win}m")

    # 2.6 Payee distinct senders
    if ("different" in low or "distinct" in low) and ("sender" in low or "sending" in low or "payer" in low or ("account" in low and ("payee" in low or "counterparty" in low))):
        return resolve_feature_spec("count_distinct", ["TRANSFER"], "counterparty.account_id", win, inc, "none", f"senders_{win}m", value_field="account_id")

    # 2.7 Device distinct people
    if re.search(r"\b(?:different|distinct)\s+(?:customers?|people)\b", low) and "device" in low:
        return resolve_feature_spec("count_distinct", ["LOGIN", "TRANSFER"], "device_id", win, inc, "none", f"dev_people_{win}m", value_field="customer.id")

    # 2.8 Customer distinct devices
    if re.search(r"\b(?:different|distinct)\s+devices?\b", low) and "log" in low:
        return resolve_feature_spec("count_distinct", ["LOGIN"], "customer.id", win, inc, "none", f"devices_{win}m", value_field="device_id")

    # 2.9 Failed logins (device vs customer)
    if ("failed" in low or "unsuccessful" in low) and ("log in" in low or "login" in low):
        join = "device_id" if ("same device" in low or "this device" in low or "the device" in low) else "customer.id"
        return resolve_feature_spec("count", ["LOGIN"], join, win, inc, "failed", f"count_{win}m_exc_customer_login_filt" if join == "customer.id" else f"dev_fail_{win}m")

    # 2.10 Customer sum across transfers or logins
    if is_sum and ("transfers or logins" in low or ("transfer" in low and "login" in low)):
        return resolve_feature_spec("sum", ["TRANSFER", "LOGIN"], "customer.id", win, inc, "none", f"cust_amt_{win}m", value_field="amount")

    # 2.11 Outgoing payments to new payees sum
    if is_sum and ("never paid before" in low or "new payee" in low) and "transfer" in low:
        return resolve_feature_spec("sum", ["TRANSFER"], "account_id", win, inc, "new_payee", f"out_new_sum_{win}m", value_field="amount")

    # 2.12 Max transfer
    if is_max and "transfer" in low and "card" not in low:
        return resolve_feature_spec("max", ["TRANSFER"], "account_id", win, inc, "none", f"tr_max_{win}m", value_field="amount")

    return f"unknown.feat_{win}m"


def _extract_direct_fact(low: str) -> str:
    """Map a direct phrase (built-in or event.*) to its exact Keyword Table name or unknown.*."""
    # Built-in facts first
    if "available balance" in low or "could still spend" in low or re.search(r"\b(?:account['’]?s?\s+)?balance\b", low):
        return "account.balance"
    if re.search(r"\bhour\b", low) and ("dhaka" in low or "clock" in low or "event" in low or "transaction" in low or "when the event happened" in low):
        return "txn.hour"
    if ("whether" in low or "matches" in low or "same as" in low or "is home" in low or "exactly" in low or "made in" in low) and ("home" in low or "usual" in low) and ("city" in low or "district" in low or "location" in low or "geo" in low or "is home" in low):
        return "txn.geo_is_home"
    if "average monthly outgoing" in low:
        if "percent" in low or "percentage" in low or "%" in low or "ratio" in low:
            return "txn.amount_pct_of_monthly_avg"
        return "event.customer.avg_monthly_out"
    if ("percent" in low or "percentage" in low) and ("monthly" in low or "avg" in low):
        return "txn.amount_pct_of_monthly_avg"
    if "confirmed" in low and "fraud" in low:
        return "counterparty.confirmed_fraud"
    if ("payee" in low or "counterparty" in low) and ("never paid before" in low or "is new" in low):
        return "counterparty.is_new"
    if "first paid" in low and ("days" in low or "calendar" in low):
        return "counterparty.first_seen_days"
    if ("added" in low or "saved" in low) and "beneficiary" in low and ("minutes" in low or "mins" in low):
        return "counterparty.mins_since_beneficiary_add"

    # Event fields
    if "risk score" in low:
        return "unknown.risk_score"
    if "event type" in low or "type of event" in low or re.fullmatch(r"(?:the|this)\s+event", low.strip()):
        return "event.type"
    if "transfer rail" in low or re.search(r"\brail\b", low):
        return "event.rail"
    if re.search(r"\bmemo\b", low) or "free text" in low:
        return "event.memo"
    if "biller category" in low or "kind of bill" in low or "type of bill" in low:
        return "event.biller_category"
    if "merchant" in low:
        if "country" in low:
            return "event.merchant.country"
        if "category" in low or "sells" in low:
            return "event.merchant.category"
        if re.fullmatch(r"(?:the\s+)?merchant(?:['’]?s?\s+(?:id|identifier))?(?:\s+(?:for|of)\s+this\s+(?:card\s+)?payment)?", low.strip()):
            return "event.merchant.id"
        slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:40] or "unknown"
        return f"unknown.{slug}"
    if "entry mode" in low or "card was used" in low:
        return "event.entry_mode"
    if "card id" in low or "card identifier" in low or "card used" in low:
        return "event.card_id"
    if "agent id" in low or "mfs agent" in low:
        return "event.agent_id"
    if "source country" in low or "remittance came from" in low:
        return "event.source_country"
    if "salary source" in low or "who paid the salary" in low or "source of the salary" in low:
        return "event.source"
    if "reset method" in low or "method of this password reset" in low or "password was reset" in low:
        return "event.method"
    if "old device" in low or "device before the change" in low or "moved away from" in low:
        return "event.old_device_id"
    if "new device" in low or "device after the change" in low or ("moved" in low and "device" in low):
        return "event.new_device_id"
    if "device id" in low or "device identifier" in low or "device used" in low:
        return "event.device_id"
    if "own account" in low or "account id" in low or "account identifier" in low:
        return "event.account_id"
    if "beneficiary" in low or "saved payee" in low or "being saved" in low or "saved as a payee" in low:
        if "bank" in low:
            return "event.beneficiary.bank"
        if "name" in low:
            return "event.beneficiary.name"
        if "account" in low:
            return "event.beneficiary.account_id"
    if "payee" in low or "counterparty" in low:
        if "first seen" in low or "first paid" in low:
            return "event.counterparty.first_seen"
        if "bank" in low:
            return "event.counterparty.bank"
        if "name" in low:
            return "event.counterparty.name"
        if "account" in low:
            return "event.counterparty.account_id"
    if "customer" in low:
        if "segment" in low:
            return "event.customer.segment"
        if "account age" in low or "opened" in low:
            return "event.customer.account_age_days"
        if "last active" in low or "last activity" in low:
            return "event.customer.last_active_days"
        if "usual city" in low or "usual district" in low or "home city" in low or "home district" in low or "home geo" in low:
            return "event.customer.home_geo"
        if "age band" in low or re.search(r"\baged?\b", low):
            return "event.customer.age_band"
        if "id" in low or "identifier" in low or re.fullmatch(r"(?:the\s+)?customer", low.strip()):
            return "event.customer.id"
    if "age band" in low or re.search(r"\baged\b", low):
        return "event.customer.age_band"
    if "login" in low and ("success" in low or "worked" in low or "succeeded" in low):
        return "event.success"
    if "ref_seq" in low or "earlier event" in low or "sequence number" in low or re.search(r"\bseq\b", low):
        return "event.ref_seq"
    if "verdict" in low:
        return "event.verdict"
    if "geo" in low or "place this event" in low or "place where this event" in low or "place where it was made" in low or "where this event" in low or re.fullmatch(r"(?:the\s+)?(?:event['’]?s?\s+)?(?:city|district|location|place)", low.strip()):
        return "event.geo"
    if "amount" in low:
        return "event.amount"

    slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:40] or "unknown"
    return f"unknown.{slug}"


def _parse_leaf_deterministic(clause: str, quotes: list[str]) -> dict[str, Any]:
    """Parse one atomic condition clause into a leaf node."""
    s = clause.strip().rstrip(".,;")
    low = s.lower()

    # Shorthand predicates from §1.7 (strictly full-clause matches so explicit comparisons like 'whether ... is false' never get hijacked)
    if re.fullmatch(r"(?:it|this)(?:['’]s|\s+is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:(?:this|the)\s+customer|they)\s+(?:has|have|had)\s+never\s+paid\s+before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.fullmatch(
        r"(?:the\s+)?(?:payee|counterparty)\s+is\s+(?:new|(?:someone|a\s+payee|a\s+person|an\s+account)\s+(?:(?:this|the)\s+customer|they)\s+(?:has|have|had)\s+never\s+paid\s+before)",
        low,
    ):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the\s+)?login(?:\s+attempt)?\s+(?:was\s+successful|succeeded|worked)", low):
        return {"fact": "event.success", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the\s+)?login(?:\s+attempt)?\s+(?:failed|was\s+unsuccessful|did\s+not\s+(?:work|succeed))", low):
        return {"fact": "event.success", "op": "eq", "value": False}
    if re.fullmatch(r"(?:the\s+)?card\s+was\s+used\s+online", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.fullmatch(r"(?:the\s+)?card\s+was\s+used\s+at\s+(?:a\s+)?(?:pos|point\s+of\s+sale)", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    m_seg = re.fullmatch(r"(?:the\s+)?customer\s+is\s+(?:a\s+|an\s+)?(student|salaried|business|elderly|expat\s+family|general)", low)
    if m_seg:
        return {"fact": "event.customer.segment", "op": "eq", "value": _ENUM_SEGMENTS[m_seg.group(1)]}
    if re.fullmatch(r"(?:(?:the\s+)?customer\s+(?:is\s+aged|['’]?s\s+age\s+band\s+is)|aged)\s+60\s+or\s+more", low):
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    m_age_short = re.fullmatch(r"(?:(?:the\s+)?customer\s+(?:is\s+aged|['’]?s\s+age\s+band\s+is)|aged)\s+(18-25|26-35|36-45|46-59|60\+)", low)
    if m_age_short:
        return {"fact": "event.customer.age_band", "op": "eq", "value": m_age_short.group(1)}
    m_age_band_in = re.fullmatch(r"(?:the\s+)?customer\s+is\s+in\s+the\s+(18-25|26-35|36-45|46-59|60\+)\s+age\s+band", low)
    if m_age_band_in:
        return {"fact": "event.customer.age_band", "op": "eq", "value": m_age_band_in.group(1)}
    m_rail_short = re.fullmatch(r".*\bsent\s+by\s+(npsb|beftn|rtgs|internal)\b", low)
    if m_rail_short:
        return {"fact": "event.rail", "op": "eq", "value": m_rail_short.group(1).upper()}

    if re.fullmatch(
        r"(?:(?:the\s+)?bank['’]?s\s+|the\s+)?analysts\s+have\s+confirmed\s+(?:this|the)\s+(?:payee|counterparty)\s+as\s+(?:a\s+)?fraudster|"
        r"(?:the\s+)?(?:payee|counterparty)\s+(?:is|has\s+been|was)\s+(?:confirmed\s+(?:by\s+(?:the\s+|the\s+bank['’]?s\s+)?analysts\s+)?as\s+(?:a\s+)?(?:fraudster|fraud)|(?:a\s+)?confirmed\s+(?:fraudster|fraud))",
        low,
    ):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}
    if re.fullmatch(
        r"(?:(?:the\s+)?(?:place(?:\s+where\s+(?:it|this\s+event)\s+was\s+made|\s+of\s+this\s+event)|geo|event['’]?s?\s+(?:city|district|geo|location))\s+(?:matches|is(?:\s+(?:the\s+same\s+as|exactly|in))?)\s+(?:the\s+)?customer['’]?s\s+(?:home|usual)\s+(?:city|district|location|geo)(?:\s+or\s+district)?|"
        r"(?:this\s+|the\s+)?(?:event|transaction|payment)\s+was\s+made\s+in\s+(?:the\s+)?customer['’]?s\s+(?:home|usual)\s+(?:city|district)(?:\s+or\s+district)?)",
        low,
    ):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": True}
    if re.fullmatch(
        r"(?:this\s+|the\s+)?(?:event|transaction|payment)\s+was\s+not\s+made\s+in\s+(?:the\s+)?customer['’]?s\s+(?:home|usual)\s+(?:city|district)(?:\s+or\s+district)?",
        low,
    ):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": False}

    m_sal = re.fullmatch(r"(?:the\s+)?salary\s+was\s+paid\s+by\s+(__q\d+__)", low)
    if m_sal:
        return {"fact": "event.source", "op": "eq", "value": _parse_value_token(m_sal.group(1).upper(), quotes, expect_fact="event.source")}
    m_remit = re.fullmatch(r"(?:the\s+)?(?:incoming\s+)?remittance\s+came\s+from\s+(__q\d+__)", low)
    if m_remit:
        return {"fact": "event.source_country", "op": "eq", "value": _parse_value_token(m_remit.group(1).upper(), quotes, expect_fact="event.source_country")}
    m_reset_via = re.fullmatch(r"(?:the\s+)?password\s+was\s+reset\s+(?:through|via|using|by)\s+(__q\d+__)", low)
    if m_reset_via:
        return {"fact": "event.method", "op": "eq", "value": _parse_value_token(m_reset_via.group(1).upper(), quotes, expect_fact="event.method")}
    m_verdict_seq = re.fullmatch(r"(?:the\s+)?verdict\s+is\s+(?:for|about)\s+(?:the\s+)?earlier\s+event\s+(?:with\s+)?seq\s+(-?\d+)", low)
    if m_verdict_seq:
        return {"fact": "event.ref_seq", "op": "eq", "value": int(m_verdict_seq.group(1))}

    m_pct_cmp = re.match(
        r"^(?:the\s+)?amount\s+is\s+(?P<rhs>(?:at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+-?\d+\s+percent|-?\d+\s+percent\s+or\s+(?:more|less))\s+of\s+(?:the\s+)?customer['’]?s\s+average\s+monthly\s+outgoing(?:\s+amount)?$",
        s,
        re.I,
    )
    if m_pct_cmp:
        rhs = m_pct_cmp.group("rhs").lower()
        num = int(re.search(r"-?\d+", rhs).group(0))
        op = "gte" if ("or more" in rhs or "at least" in rhs) else ("lte" if ("or less" in rhs or "no more than" in rhs) else ("gt" if "more than" in rhs else "lt"))
        return {"fact": "txn.amount_pct_of_monthly_avg", "op": op, "value": num}

    # "... <N> minutes/days ago|before this ... [or less/more]"
    m_ago_cmp = re.search(
        r"(?P<op_phrase>(?:-?\d+)\s+(?:minutes?|days?)\s+(?:ago|before\s+this\s+(?:event|one|payment|transfer|cash-out))\s+(?:or\s+less|or\s+more)|"
        r"(?:more\s+than|less\s+than|at\s+least|no\s+more\s+than)\s+-?\d+\s+(?:minutes?|days?)\s+(?:ago|before\s+this\s+(?:event|one|payment|transfer|cash-out)))\s*$",
        s,
        re.I,
    )
    if m_ago_cmp:
        tail = m_ago_cmp.group("op_phrase").lower()
        num = int(re.search(r"-?\d+", tail).group(0))
        if "or less" in tail or "no more than" in tail:
            op = "lte"
        elif "or more" in tail or "at least" in tail:
            op = "gte"
        elif "more than" in tail:
            op = "gt"
        else:
            op = "lt"
        if "days" in tail or "day" in tail:
            fact = _extract_direct_fact(low)
        else:
            fact = _extract_feature_from_phrase(low) or _extract_direct_fact(low)
        return {"fact": fact, "op": op, "value": num}

    m_since = re.match(
        r"^it\s+has\s+been\s+(?P<op_num>(?:at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+-?\d+\s+minutes?|-?\d+\s+minutes?\s+or\s+(?:more|less))\s+since\s+(?P<subj>.+)$",
        s,
        re.I,
    )
    if m_since:
        op_num = m_since.group("op_num").lower()
        num = int(re.search(r"-?\d+", op_num).group(0))
        if "or less" in op_num or "no more than" in op_num:
            op = "lte"
        elif "or more" in op_num or "at least" in op_num:
            op = "gte"
        elif "more than" in op_num:
            op = "gt"
        else:
            op = "lt"
        subj_low = m_since.group("subj").strip().lower()
        fact = _extract_feature_from_phrase(subj_low + " minutes ago") or _extract_direct_fact(subj_low)
        return {"fact": fact, "op": op, "value": num}

    m_inactive = re.match(
        r"^(?:the\s+)?customer\s+(?:has|had)\s+not\s+been\s+active\s+for\s+(?P<rhs>(?:at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+-?\d+\s+days?|-?\d+\s+days?\s+or\s+(?:more|less))(?:\s+before\s+tonight)?$",
        s,
        re.I,
    )
    if m_inactive:
        rhs = m_inactive.group("rhs").lower()
        num = int(re.search(r"-?\d+", rhs).group(0))
        op = "gte" if ("or more" in rhs or "at least" in rhs) else ("lte" if ("or less" in rhs or "no more than" in rhs) else ("gt" if "more than" in rhs else "lt"))
        return {"fact": "event.customer.last_active_days", "op": op, "value": num}

    # Embedded threshold in windowed clauses (count / sum "add up to" / "total" / "come to"):
    m_sum_addup = re.search(
        r"\b(?:adds?\s+up\s+to|totals?|totalled|comes?\s+to)\s+(?P<rhs>(?:at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+-?\d+(?:\s+taka)?|-?\d+(?:\s+taka)?\s+or\s+(?:more|less))(?:\s*,\s*(?:not\s+counting|without\s+counting|not\s+including|excluding|counting|including|with)\b[^,]*)?\s*$",
        s,
        re.I,
    )
    if m_sum_addup and "minute" in low:
        rhs = m_sum_addup.group("rhs").lower()
        num = int(re.search(r"-?\d+", rhs).group(0))
        op = "gte" if ("or more" in rhs or "at least" in rhs) else ("lte" if ("or less" in rhs or "no more than" in rhs) else ("gt" if "more than" in rhs else "lt"))
        fact = _extract_feature_from_phrase(low) or "unknown.sum"
        return {"fact": fact, "op": op, "value": num}

    m_embedded = re.search(
        r"(?P<op_num>(?:more\s+than|less\s+than|at\s+least|no\s+more\s+than)\s+\d+|\d+\s+or\s+more|\d+\s+or\s+less)\s+"
        r"(?:times?\b|different\b|distinct\b|earlier\b|outgoing\b|transfers?\b|bill\b|cash-outs?\b|logins?\b|sim\s+swaps?\b|unsuccessful\b|failed\b|card\b|mfs\b)",
        s,
        re.I,
    )
    if m_embedded and ("minute" in low or "minutes" in low):
        phrase = m_embedded.group("op_num").lower()
        num = int(re.search(r"\d+", phrase).group(0))
        if "or more" in phrase or "at least" in phrase:
            op = "gte"
        elif "or less" in phrase or "no more than" in phrase:
            op = "lte"
        elif "more than" in phrase:
            op = "gt"
        else:
            op = "lt"
        fact = _extract_feature_from_phrase(low) or "unknown.count"
        return {"fact": fact, "op": op, "value": num}

    # Standard operator splits
    m_miss = re.match(r"^(?P<subj>.+?)\s+is\s+missing\s+or\s+null\b", s, re.I)
    if m_miss:
        subj = m_miss.group("subj").strip()
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        return {"fact": fact, "op": "is_missing", "value": None}

    m_ca_empty = re.match(r"^(?P<subj>.+?)\s+contains\s+any\s+of\s+an\s+empty\s+list\s+of\s+values\b", s, re.I)
    if m_ca_empty:
        subj = m_ca_empty.group("subj").strip()
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        return {"fact": fact, "op": "contains_any", "value": []}

    m_ca = re.match(r"^(?P<subj>.+?)\s+contains\s+any\s+of\s+these(?:\s*,\s*ignoring\s+case)?\s*:\s*(?P<rhs>.+)$", s, re.I)
    if m_ca:
        subj, rhs = m_ca.group("subj"), m_ca.group("rhs")
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        vals = _extract_masked_quotes(rhs, quotes)
        return {"fact": fact, "op": "contains_any", "value": vals}

    m_in = re.match(r"^(?P<subj>.+?)\s+is\s+(?P<kind>one\s+of|none\s+of)\s+(?P<rhs>.+)$", s, re.I)
    if m_in:
        subj, kind, rhs = m_in.group("subj"), m_in.group("kind").lower(), m_in.group("rhs")
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        op = "not_in" if "none" in kind else "in"
        vals = _parse_value_list(rhs, quotes, expect_fact=fact)
        return {"fact": fact, "op": op, "value": vals}

    m_neq = re.match(r"^(?P<subj>.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(?P<rhs>.+)$", s, re.I)
    if m_neq:
        subj, rhs = m_neq.group("subj"), m_neq.group("rhs")
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        val = _parse_value_token(rhs, quotes, expect_fact=fact)
        return {"fact": fact, "op": "neq", "value": val}

    m_eq = re.match(r"^(?P<subj>.+?)\s+(?:is\s+equal\s+to|equals)\s+(?P<rhs>.+)$", s, re.I)
    if m_eq:
        subj, rhs = m_eq.group("subj"), m_eq.group("rhs")
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        val = _parse_value_token(rhs, quotes, expect_fact=fact)
        return {"fact": fact, "op": "eq", "value": val}

    m_cmp = re.match(
        r"^(?P<subj>.+?)\s+(?:is|was|are|were)\s+(?P<rhs>(?:at\s+least|no\s+more\s+than|more\s+than|less\s+than)\s+-?\d+(?:\s+(?:taka|days?|minutes?|times?))?|-?\d+(?:\s+(?:taka|days?|minutes?|times?))?\s+or\s+(?:more|less))\s*$",
        s,
        re.I,
    )
    if m_cmp:
        subj, rhs = m_cmp.group("subj"), m_cmp.group("rhs").lower()
        num = int(re.search(r"-?\d+", rhs).group(0))
        if "or more" in rhs or "at least" in rhs:
            op = "gte"
        elif "or less" in rhs or "no more than" in rhs:
            op = "lte"
        elif "more than" in rhs:
            op = "gt"
        else:
            op = "lt"
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        if fact == "event.customer.age_band" and op == "gte" and num == 60:
            return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
        return {"fact": fact, "op": op, "value": num}

    m_simple_is = re.match(r"^(?P<subj>.+)\s+is\s+(?P<rhs>.+)$", s, re.I)
    if m_simple_is:
        subj, rhs = m_simple_is.group("subj"), m_simple_is.group("rhs")
        fact = _extract_feature_from_phrase(subj.lower()) or _extract_direct_fact(subj.lower())
        val = _parse_value_token(rhs, quotes, expect_fact=fact)
        return {"fact": fact, "op": "eq", "value": val}

    return {"fact": "unknown.unparsed_clause", "op": "eq", "value": True}


# ---------------------------------------------------------------------------
# Proper Recursive-Descent Boolean Grammar Parser (§1.7)
# ---------------------------------------------------------------------------

_VALUE_ITEM_PAT = (
    r"(?:"
    r"the\s+string\s+__Q\d+__"
    r"|the\s+number\s+-?\d+(?![A-Za-z0-9_])"
    r"|__Q\d+__"
    r"|(?:18-25|26-35|36-45|46-59|60\+)(?![A-Za-z0-9_])"
    r"|-?\d+(?:\s+taka)?(?![A-Za-z0-9_+-])"
    r"|(?:true|false|null)(?![A-Za-z0-9_])"
    r"|(?:NPSB|BEFTN|RTGS|INTERNAL|ONLINE|POS|FRAUD|LEGIT)(?![A-Za-z0-9_])"
    r"|(?:(?:a|an)\s+)?(?:login|device\s+change|sim\s+swap|password\s+reset|beneficiary\s+add|transfer|mfs\s+cash-out|card\s+payment|bill\s+payment|salary\s+credit|incoming\s+remittance|analyst\s+verdict)(?![A-Za-z0-9_])"
    r"|(?:(?:a|an)\s+)?(?:expat[\s_]famil(?:y|ies)|(?:student|salaried|business|elderly|general)(?:\s+customers?)?)(?![A-Za-z0-9_])"
    r")"
)

_PROTECT_PATTERNS = (
    r"\([^)]*\)",
    r"\bcounting\s+transfers\s*,\s*mfs\s+cash-outs\s*,\s*card\s+payments\s+and\s+bill\s+payments\b",
    r",?\s*\b(?:a\s+)?transfers?\s*,\s*mfs\s+cash-outs?\s*,\s*card\s+payments?\s+(?:and|or)\s+bill\s+payments?\b\s*,?",
    r"\b(?:mfs\s+cash-outs?|transfers?)\s+(?:or|and)\s+(?:transfers?|mfs\s+cash-outs?)\b",
    r"\bthis\s+(?:event|payment|transfer|card\s+payment|mfs\s+cash-out)\s+(?:and|or)\s+(?:the\s+|the\s+account['’]?s\s+)?earlier\b",
    r",\s*counting\s+this\s+(?:event|payment|transfer|one)(?:\s+(?:too|as\s+well)|\s+if\s+it\b[^,]*)?\s*(?:,(?=\s*(?:is|was|are|were|equals?|contains|across|in\s+the\s+\d+|during\s+the\s+\d+|over\s+the\s+\d+|within\s+the\s+\d+)\b))?",
    r"\btransfers?\s+(?:or|and)\s+logins?\b",
    r"\blogins?\s+(?:or|and)\s+transfers?\b",
    r"\blogged\s+in\s+(?:or|and)\s+made\s+transfers?\b",
    r"\b(?:usual|home)\s+city\s+or\s+district\b",
    r"\bwith\s+both\s+ends\s+of\s+the\s+window\s+included\b",
    r"\bor\s+more\b",
    r"\bor\s+less\b",
    r"\bmissing\s+or\s+null\b",
    r",\s*counted\s+on\s+a\s+calendar\s+in\s+dhaka\s*,?",
    r",\s*rounded\s+down\b",
    r",\s*in\s+the\s+\d+\s+minutes?\s+before\s+this\s+(?:event|one|payment|transfer)\b",
    r"\bcontains\s+any\s+of\s+an\s+empty\s+list\s+of\s+values(?:\s*,\s*which\s+is\s+never\s+true)?",
    r"\bis\s+(?:one|none)\s+of\s+an\s+empty\s+list\s+of\s+values(?:\s*,\s*which\s+is\s+(?:never|always)\s+true)?",
    r"\bcontains\s+any\s+of\s+these(?:\s*,\s*ignoring\s+case)?\s*:\s*__Q\d+__(?:\s*,\s*__Q\d+__)*(?:\s*,?\s*(?:and|or)\s+__Q\d+__)?",
    rf"\bis\s+(?:one|none)\s+of\s+(?:these\s*:\s*)?{_VALUE_ITEM_PAT}(?:\s*,\s*{_VALUE_ITEM_PAT})*(?:\s*,?\s*(?:and|or)\s+{_VALUE_ITEM_PAT}(?!\s+(?:is|was|are|were|has|have|had|contains|equals)\b))?",
    r",\s*(?:not\s+counting|without\s+counting|not\s+including|excluding|including|with\s+this\s+event\s+not\s+counting|with\s+(?:this|the\s+current)\s+(?:event|payment|transfer)\s+(?:included|counted(?:\s+(?:as\s+well|too))?)|(?:(?:where|with)\s+)?(?:the\s+current|this)\s+(?:event|payment|transfer|one)\s+(?:does\s+not\s+count|not\s+counting|not\s+included|excluded|included|(?:not\s+)?counted(?:\s+(?:as\s+well|too))?|(?:also\s+)?count(?:s|ing))|counting\s+(?:this|the\s+current)\s+(?:event|payment|transfer|one))[^,]*(?:,(?=\s*(?:is|was|are|were|equals?|contains|total\w*|adds?\s+up|comes?\s+to|(?:in|during|over|within)\s+the\s+(?:preceding\s+|previous\s+|past\s+|last\s+)?\d+)\b))?",
)
_PROTECT_RE = re.compile("|".join(_PROTECT_PATTERNS), re.I)

_TOKEN_RE = re.compile(
    r"(?P<NOT>\bit\s+is\s+not\s+the\s+case\s+that\b)"
    r"|(?P<EMPTY_ALL>\ball\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+are\s+met)?(?:\s*,\s*which\s+is\s+always\s+true)?\b)"
    r"|(?P<EMPTY_ANY>\bany(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:is\s+(?:true|met)|are\s+met))?(?:\s*,\s*which\s+is\s+never\s+true)?\b)"
    r"|(?P<COLON_ALL>\b(?:all\s+of\s+these(?:\s+hold|\s+come\s+together)?|both\s+of\s+these(?:\s+hold|\s+come\s+together)?|(?:two|three|four|five|\d+)\s+things(?:\s+come\s+together|\s+hold)?)\s*:)"
    r"|(?P<COLON_ANY>\bany\s+one\s+of\s+these(?:\s+holds)?\s*:)"
    r"|(?P<BOTH>\bboth\b)"
    r"|(?P<EITHER>\beither\b)"
    r"|(?P<SEMI_AND>;\s*and(?:\s+on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?)?\b)"
    r"|(?P<SEMI_OR>;\s*or\b)"
    r"|(?P<SEMI>;)"
    r"|(?P<DOT_SEP>\.\s+(?=[A-Z]))"
    r"|(?P<COMMA_AND>,\s*and(?:\s+on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?)?\b)"
    r"|(?P<COMMA_OR_ELSE>,\s*or\s+else\b)"
    r"|(?P<COMMA_OR>,\s*or\b)"
    r"|(?P<AND>\band(?:\s+on\s+top\s+of\s+(?:both\s+of\s+those|all\s+of\s+those|that)\s*,?)?\b)"
    r"|(?P<OR_ELSE>\bor\s+else\b)"
    r"|(?P<OR>\bor\b)"
    r"|(?P<COMMA>,)",
    re.I,
)


class _CondParser:
    """Recursive-descent parser over protected condition text tokens."""

    def __init__(self, text: str, quotes: list[str]) -> None:
        self.text = text
        self.quotes = quotes
        protected: list[tuple[int, int]] = [(m.start(), m.end()) for m in _PROTECT_RE.finditer(text)]

        def _in_prot(pos: int) -> bool:
            return any(a <= pos < b for a, b in protected)

        self.tokens: list[tuple[str, int, int]] = []
        for m in _TOKEN_RE.finditer(text):
            if _in_prot(m.start()):
                continue
            kind = m.lastgroup
            assert kind is not None
            self.tokens.append((kind, m.start(), m.end()))
        self.pos = 0

    def _peek(self) -> tuple[str, int, int] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _advance(self) -> tuple[str, int, int]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse_top(self) -> dict[str, Any]:
        node = self._parse_semi_expr()
        return node

    def _parse_semi_expr(self) -> dict[str, Any]:
        items = [self._parse_expr()]
        comb: str | None = None
        while (tok := self._peek()) is not None and tok[0] in ("SEMI_AND", "SEMI_OR"):
            kind = "all" if tok[0] == "SEMI_AND" else "any"
            if comb is None:
                comb = kind
            self._advance()
            items.append(self._parse_expr())
        if len(items) == 1:
            return items[0]
        return {comb or "all": items}

    def _parse_expr(self) -> dict[str, Any]:
        items = [self._parse_term()]
        comb: str | None = None
        while (tok := self._peek()) is not None and tok[0] in ("COMMA_AND", "COMMA_OR", "AND", "OR"):
            kind = "all" if tok[0] in ("COMMA_AND", "AND") else "any"
            if comb is not None and kind != comb:
                break
            comb = kind
            self._advance()
            items.append(self._parse_term())
        if len(items) == 1:
            return items[0]
        return {comb or "all": items}

    def _parse_term(self) -> dict[str, Any]:
        tok = self._peek()
        if tok is None:
            return {"fact": "unknown.unparsed_clause", "op": "eq", "value": True}

        kind, start, end = tok
        # If there is non-whitespace leaf text BEFORE the next token, parse that leaf up to the token!
        if kind in ("SEMI_AND", "SEMI_OR", "COMMA_AND", "COMMA_OR", "AND", "OR", "COMMA"):
            return {"fact": "unknown.unparsed_clause", "op": "eq", "value": True}

        if kind == "EMPTY_ALL":
            self._advance()
            return {"all": []}
        if kind == "EMPTY_ANY":
            self._advance()
            return {"any": []}
        if kind == "NOT":
            self._advance()
            return {"not": self._parse_term()}
        if kind == "BOTH":
            self._advance()
            left = self._parse_term()
            nxt = self._peek()
            if nxt is not None and nxt[0] in ("COMMA_AND", "AND"):
                self._advance()
                right = self._parse_term()
                return {"all": [left, right]}
            return {"all": [left]}
        if kind == "EITHER":
            self._advance()
            items = [self._parse_term()]
            while (nxt := self._peek()) is not None and nxt[0] == "COMMA":
                self._advance()
                items.append(self._parse_term())
            nxt = self._peek()
            if nxt is not None and nxt[0] in ("COMMA_OR", "OR"):
                self._advance()
                items.append(self._parse_term())
            return {"any": items}
        if kind in ("COLON_ALL", "COLON_ANY"):
            self._advance()
            grp_key = "all" if kind == "COLON_ALL" else "any"
            items = [self._parse_term()]
            while (nxt := self._peek()) is not None and nxt[0] in ("COMMA", "COMMA_AND", "COMMA_OR", "AND", "OR"):
                # Stop before an outer-level conjunction only on semicolon; inside colon group consume comma/and/or list
                self._advance()
                items.append(self._parse_term())
            return {grp_key: items}

        return {"fact": "unknown.unparsed_clause", "op": "eq", "value": True}


class _SliceCondParser(_CondParser):
    """Cursor-aware recursive-descent parser that slices leaf spans accurately."""

    def __init__(self, text: str, quotes: list[str]) -> None:
        super().__init__(text, quotes)
        self.cursor = 0

    def _skip_ws(self) -> None:
        while self.cursor < len(self.text) and self.text[self.cursor].isspace():
            self.cursor += 1

    def _next_token_at_cursor(self) -> tuple[str, int, int] | None:
        self._skip_ws()
        while self.pos < len(self.tokens) and self.tokens[self.pos][1] < self.cursor:
            self.pos += 1
        if self.pos >= len(self.tokens):
            return None
        tok = self.tokens[self.pos]
        if tok[1] == self.cursor:
            return tok
        return None

    def _next_delim(self) -> tuple[str, int, int] | None:
        while self.pos < len(self.tokens) and self.tokens[self.pos][1] < self.cursor:
            self.pos += 1
        if self.pos >= len(self.tokens):
            return None
        return self.tokens[self.pos]

    def parse_top(self) -> dict[str, Any]:
        node = self._parse_semi_expr()
        leftover = self.text[self.cursor:].strip(" .,;")
        if leftover:
            extra = {"fact": "unknown.unparsed_clause", "op": "eq", "value": True}
            if isinstance(node, dict) and "all" in node:
                node["all"].append(extra)
            else:
                node = {"all": [node, extra]}
        return node

    def _parse_semi_expr(self) -> dict[str, Any]:
        items = [self._parse_expr()]
        comb: str | None = None
        while (tok := self._next_token_at_cursor()) is not None and tok[0] in ("SEMI_AND", "SEMI_OR", "SEMI"):
            kind = "any" if tok[0] == "SEMI_OR" else "all"
            if comb is None:
                comb = kind
            self.pos += 1
            self.cursor = tok[2]
            items.append(self._parse_expr())
        if len(items) == 1:
            return items[0]
        return {comb or "all": items}

    def _parse_expr(self, *, stop_on_comma: bool = False, only_bare_conj: bool = False) -> dict[str, Any]:
        items = [self._parse_term(in_group=stop_on_comma)]
        comb: str | None = None
        if only_bare_conj:
            allowed: tuple[str, ...] = ("AND", "OR")
        elif stop_on_comma:
            allowed = ("COMMA_AND", "COMMA_OR", "AND", "OR", "DOT_SEP")
        else:
            allowed = ("COMMA_AND", "COMMA_OR", "AND", "OR", "DOT_SEP", "COMMA")
        while (tok := self._next_token_at_cursor()) is not None and tok[0] in allowed:
            kind = "all" if tok[0] in ("COMMA_AND", "AND", "DOT_SEP", "COMMA") else "any"
            if comb is not None and kind != comb:
                break
            comb = kind
            self.pos += 1
            self.cursor = tok[2]
            items.append(self._parse_term(in_group=stop_on_comma))
        if len(items) == 1:
            return items[0]
        return {comb or "all": items}

    def _parse_term(self, *, in_group: bool = False) -> dict[str, Any]:
        tok = self._next_token_at_cursor()
        if tok is not None:
            kind, _, end = tok
            if kind == "EMPTY_ALL":
                self.pos += 1
                self.cursor = end
                return {"all": []}
            if kind == "EMPTY_ANY":
                self.pos += 1
                self.cursor = end
                return {"any": []}
            if kind == "NOT":
                self.pos += 1
                self.cursor = end
                nxt = self._next_token_at_cursor()
                if not in_group and (nxt is None or nxt[0] not in ("BOTH", "EITHER", "COLON_ALL", "COLON_ANY")):
                    return {"not": self._parse_expr(stop_on_comma=True, only_bare_conj=True)}
                return {"not": self._parse_term(in_group=True)}
            if kind == "BOTH":
                self.pos += 1
                self.cursor = end
                left = self._parse_term(in_group=True)
                nxt = self._next_token_at_cursor()
                if nxt is not None and nxt[0] in ("COMMA_AND", "AND"):
                    self.pos += 1
                    self.cursor = nxt[2]
                    right = self._parse_term(in_group=True)
                    return {"all": [left, right]}
                return {"all": [left]}
            if kind == "EITHER":
                self.pos += 1
                self.cursor = end
                items = [self._parse_term(in_group=True)]
                while (nxt := self._next_token_at_cursor()) is not None and nxt[0] == "COMMA":
                    self.pos += 1
                    self.cursor = nxt[2]
                    items.append(self._parse_term(in_group=True))
                nxt = self._next_token_at_cursor()
                if nxt is not None and nxt[0] in ("COMMA_OR", "OR", "COMMA_OR_ELSE", "OR_ELSE"):
                    self.pos += 1
                    self.cursor = nxt[2]
                    items.append(self._parse_term(in_group=True))
                while (nxt := self._next_token_at_cursor()) is not None and nxt[0] in ("COMMA_OR_ELSE", "OR_ELSE"):
                    self.pos += 1
                    self.cursor = nxt[2]
                    items.append(self._parse_term(in_group=True))
                return {"any": items}
            if kind in ("COLON_ALL", "COLON_ANY"):
                self.pos += 1
                self.cursor = end
                grp_key = "all" if kind == "COLON_ALL" else "any"
                items = [self._parse_term(in_group=True)]
                while (nxt := self._next_token_at_cursor()) is not None and nxt[0] in (
                    "COMMA", "COMMA_AND", "COMMA_OR", "AND", "OR", "SEMI_AND", "SEMI_OR", "SEMI"
                ):
                    if nxt[0] in ("SEMI_AND", "SEMI_OR"):
                        if not ((grp_key == "all" and nxt[0] == "SEMI_AND") or (grp_key == "any" and nxt[0] == "SEMI_OR")):
                            break
                    self.pos += 1
                    self.cursor = nxt[2]
                    items.append(self._parse_term(in_group=True))
                return {grp_key: items}

        # Leaf span up to next delimiter token
        nxt = self._next_delim()
        end_idx = nxt[1] if nxt is not None else len(self.text)
        leaf_text = self.text[self.cursor:end_idx].strip(" ,;")
        self.cursor = end_idx
        return _parse_leaf_deterministic(leaf_text, self.quotes)


def _parse_condition_recursive(text: str, quotes: list[str], depth: int = 1) -> dict[str, Any]:
    _ = depth
    parser = _SliceCondParser(text.strip(), quotes)
    return parser.parse_top()


def compile_rule_deterministic(text: str) -> dict[str, Any]:
    """Deterministically compile an English rule text into {when, then, stop}."""
    outcome = parse_outcome_and_stop(text)
    if outcome is None:
        raise CompilationFailedError(f"Could not extract outcome/stop from rule text: {text!r}")
    then_obj, stop_flag = outcome

    cond_raw = _strip_outcome_clause(text)
    masked, quotes = _mask_quotes(cond_raw)
    when_ast = _parse_condition_recursive(masked, quotes, depth=1)

    return {
        "when": when_ast,
        "then": then_obj,
        "stop": stop_flag,
    }


# ---------------------------------------------------------------------------
# Hybrid Compiler with SHA-256 Cache, Parallel LLM + Verifier + Repair + Fallback
# ---------------------------------------------------------------------------

def _build_system_prompt() -> str:
    feat_lines = []
    for name in sorted(FEATURE_SPECS.keys()):
        s = FEATURE_SPECS[name]
        ev = ",".join(sorted(s.event_types))
        inc = "inc" if s.include_current else "exc"
        feat_lines.append(
            f"- {name}: {s.agg}({s.value_field or '*'}) on [{ev}] key={s.join_key} win={s.window_minutes}m {inc} filter={s.filter_tag}"
        )
    return (
        "Compile one banking fraud rule from English into JSON with key \"when\" only.\n"
        "Condition AST (max depth 5):\n"
        "- {\"all\": [cond,...]} | {\"any\": [cond,...]} | {\"not\": cond} | {\"fact\": \"<keyword>\", \"op\": \"<op>\", \"value\": <val>}\n"
        "Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.\n"
        "Rules:\n"
        "- \"X or more\"/\"at least X\" -> gte; \"X or less\"/\"no more than X\" -> lte; \"more than\" -> gt; \"less than\" -> lt.\n"
        "- \"is not equal to\"/\"is something other than\" -> op=\"neq\" (NEVER not(eq)).\n"
        "- \"it is not the case that ...\" wraps the full negated group (e.g. {\"not\": {\"all\": [A, B]}}).\n"
        "- f.new_device is ONLY for latest/last/earlier device change; current event uses event.new_device_id.\n"
        "- txn.geo_is_home means geo is exactly customer.home_geo (boolean).\n"
        "- \"is none of\" -> op=\"not_in\" (list); \"is one of\" -> op=\"in\" (list); \"is missing or null\" -> op=\"is_missing\", value=null.\n"
        "- \"contains any of these, ignoring case\" -> op=\"contains_any\" (list of strings).\n"
        "- Copy double-quoted strings VERBATIM (case, spacing, Bangla UTF-8). Respect explicit types: \"the number 1\" -> 1, \"the string \\\"7000\\\"\" -> \"7000\".\n"
        "- If a concept or window is NOT in the Keyword Table below, MUST use fact=\"unknown.<snake_case>\" (never pick a close window).\n\n"
        "Built-in facts (8): " + ", ".join(sorted(BUILTIN_FACTS)) + "\n"
        "Event fields (36): " + ", ".join(sorted(VALID_EVENT_FIELDS)) + "\n"
        "Features (49):\n" + "\n".join(feat_lines)
    )


_SYSTEM_PROMPT = _build_system_prompt()


def _postprocess_llm_when(node: Any, text: str) -> Any:
    """Normalize LLM condition AST: resolve legacy feature specs if any, normalize ints, validate keywords."""
    if not isinstance(node, dict):
        return node
    if "all" in node and isinstance(node["all"], list):
        return {"all": [_postprocess_llm_when(c, text) for c in node["all"]]}
    if "any" in node and isinstance(node["any"], list):
        return {"any": [_postprocess_llm_when(c, text) for c in node["any"]]}
    if "not" in node:
        return {"not": _postprocess_llm_when(node["not"], text)}

    kind = node.get("kind")
    op = node.get("op", "eq")
    val = node.get("value")
    if isinstance(val, float) and val.is_integer():
        val = int(val)
    if isinstance(val, list):
        val = [int(x) if isinstance(x, float) and x.is_integer() else x for x in val]

    if kind == "feature":
        fact_name = resolve_feature_spec(
            agg=str(node.get("agg", "other")),
            event_types=list(node.get("event_types") or []),
            join_key=str(node.get("join_key", "other")),
            window_m=int(node.get("window_m") or 0),
            include_current=bool(node.get("include_current", False)),
            filter_tag=str(node.get("filter_tag", "none")),
            slug=str(node.get("slug", "feature")),
        )
        return {"fact": fact_name, "op": op, "value": val}
    if kind == "unknown":
        slug = str(node.get("slug", "unknown")).strip(".") or "unknown"
        return {"fact": f"unknown.{slug}", "op": op, "value": val}
    if "fact" in node:
        fact_name = str(node["fact"])
        if fact_name not in ALL_KNOWN_KEYWORDS and not fact_name.startswith("unknown."):
            fact_name = f"unknown.{re.sub(r'[^a-z0-9_]+', '_', fact_name.lower()).strip('_') or 'unknown'}"
        return {"fact": fact_name, "op": op, "value": val}
    return node


DEFAULT_OPENROUTER_MODELS = [
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-4-31b-it:free",
]

DEFAULT_OPENROUTER_REPAIR_MODELS = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
]


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    s = raw_text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.S).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            return json.loads(s[start:end + 1])
        raise


class RuleCompiler:
    """Thread/async-safe rule compiler with SHA-256 caching, verifier, semaphore, and multi-provider LLM."""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any]] = {}
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._client: httpx.AsyncClient | None = None
        self._llm_sem = asyncio.Semaphore(3)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=0.5, read=2.5, write=0.5, pool=0.5)
            )
        return self._client

    async def _call_llm_json(
        self,
        user_prompt: str,
        *,
        use_fallback: bool = False,
        prefer_repair_models: bool = False,
    ) -> dict[str, Any]:
        api_key = (
            os.getenv("FALLBACK_LLM_API_KEY" if use_fallback else "LLM_API_KEY", "").strip()
            or ("" if use_fallback else os.getenv("OPENROUTER_API_KEY", "").strip())
        )
        if not api_key:
            raise RuntimeError("No LLM API key configured")

        default_provider = "openrouter" if api_key.startswith("sk-or-") else "gemini"
        provider = os.getenv(
            "FALLBACK_LLM_PROVIDER" if use_fallback else "LLM_PROVIDER",
            default_provider,
        ).strip().lower()
        model_cfg = os.getenv("FALLBACK_LLM_MODEL" if use_fallback else "LLM_MODEL", "").strip()
        base_url = os.getenv("FALLBACK_LLM_BASE_URL" if use_fallback else "LLM_BASE_URL", "").strip()

        client = self._get_client()

        async with self._llm_sem:
            if provider == "gemini":
                model = model_cfg or "gemini-2.5-flash"
                url = base_url or f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                body = {
                    "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {
                        "temperature": 0.0,
                        "maxOutputTokens": 1024,
                        "responseMimeType": "application/json",
                    },
                }
                resp = await client.post(url, json=body)
                resp.raise_for_status()
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                return _extract_json_object(text)

            default_urls = {
                "openai": "https://api.openai.com/v1/chat/completions",
                "cerebras": "https://api.cerebras.ai/v1/chat/completions",
                "groq": "https://api.groq.com/openai/v1/chat/completions",
                "openrouter": "https://openrouter.ai/api/v1/chat/completions",
            }
            url = base_url or default_urls.get(provider, "https://api.openai.com/v1/chat/completions")
            headers: dict[str, str] = {"Authorization": f"Bearer {api_key}"}

            if provider == "openrouter":
                headers["HTTP-Referer"] = "https://bytecity-nightwatch.local"
                headers["X-Title"] = "ByteCity-NightWatch"
                if model_cfg:
                    models = [m.strip() for m in model_cfg.split(",") if m.strip()]
                else:
                    models = list(DEFAULT_OPENROUTER_REPAIR_MODELS if prefer_repair_models else DEFAULT_OPENROUTER_MODELS)
                body = {
                    "model": models[0],
                    "models": models,
                    "temperature": 0.0,
                    "max_tokens": 1024,
                    "reasoning": {"effort": "none"},
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                resp = await client.post(url, headers=headers, json=body)
                if resp.status_code == 400:
                    body.pop("response_format", None)
                    body.pop("reasoning", None)
                    resp = await client.post(url, headers=headers, json=body)
            else:
                model = model_cfg or ("gpt-4.1-mini" if provider == "openai" else "gpt-oss-120b")
                body = {
                    "model": model,
                    "temperature": 0.0,
                    "max_tokens": 1024,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": _SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                resp = await client.post(url, headers=headers, json=body)

            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            return _extract_json_object(text)

    async def compile_single_rule(self, rule: dict[str, Any], *, deadline: float) -> dict[str, Any]:
        """Compile a single rule dict into {id, priority, enabled, when, then, stop}."""
        rule_id = rule["id"]
        priority = rule["priority"]
        enabled = bool(rule["enabled"])

        if not enabled:
            return {
                "id": rule_id,
                "priority": priority,
                "enabled": False,
                "when": {"all": []},
                "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                "stop": False,
            }

        text = rule["text"]
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        cached = self._cache.get(key)
        if cached is not None:
            return {
                "id": rule_id,
                "priority": priority,
                "enabled": True,
                "when": cached["when"],
                "then": cached["then"],
                "stop": cached["stop"],
            }

        # Deterministic parse first (<1ms) + verify
        det_compiled: dict[str, Any] | None = None
        det_hard: list[str] = ["not_run"]
        det_soft: list[str] = []
        try:
            det_compiled = compile_rule_deterministic(text)
            det_hard, det_soft = verify_compiled_rule(text, det_compiled)
        except Exception:
            det_compiled = None

        mode = os.getenv("COMPILER_MODE", "auto").lower()
        has_llm_key = bool((os.getenv("LLM_API_KEY", "") or os.getenv("OPENROUTER_API_KEY", "")).strip())

        det_serial = json.dumps(det_compiled["when"]) if det_compiled is not None else ""
        det_clean = (
            det_compiled is not None
            and not det_hard
            and not det_soft
            and "unknown." not in det_serial
            and "unparsed" not in det_serial
        )
        if mode == "deterministic" or not has_llm_key or (mode == "auto" and det_clean):
            if det_compiled is not None and not det_hard:
                self._cache[key] = det_compiled
                return {
                    "id": rule_id,
                    "priority": priority,
                    "enabled": True,
                    **det_compiled,
                }

        # LLM path (when key available and mode is llm, or deterministic had doubts/unknowns)
        if has_llm_key and time.monotonic() < deadline - 0.5:
            outcome = parse_outcome_and_stop(text)
            if outcome is not None:
                then_obj, stop_flag = outcome
                use_fallback = time.monotonic() < self._circuit_open_until
                try:
                    raw = await self._call_llm_json(f"Rule text:\n{text}", use_fallback=use_fallback)
                    when_ast = _postprocess_llm_when(raw.get("when", raw), text)
                    candidate = {"when": when_ast, "then": then_obj, "stop": stop_flag}
                    hard, _ = verify_compiled_rule(text, candidate)
                    if hard and time.monotonic() < deadline - 1.2:
                        repair_prompt = (
                            f"Rule text:\n{text}\n\n"
                            f"FAILED CHECKS: {hard}\n"
                            f"PREVIOUS: {json.dumps(candidate['when'], ensure_ascii=False)}\n"
                            f"Fix only these."
                        )
                        raw2 = await self._call_llm_json(
                            repair_prompt,
                            use_fallback=bool(os.getenv("FALLBACK_LLM_API_KEY")),
                            prefer_repair_models=True,
                        )
                        when2 = _postprocess_llm_when(raw2.get("when", raw2), text)
                        cand2 = {"when": when2, "then": then_obj, "stop": stop_flag}
                        hard2, _ = verify_compiled_rule(text, cand2)
                        if not hard2 or len(hard2) < len(hard):
                            candidate = cand2
                            hard = hard2
                    self._consecutive_failures = 0
                    if not hard or det_compiled is None:
                        self._cache[key] = candidate
                        return {"id": rule_id, "priority": priority, "enabled": True, **candidate}
                except Exception:
                    self._consecutive_failures += 1
                    if self._consecutive_failures >= 3:
                        self._circuit_open_until = time.monotonic() + 30.0

        if det_compiled is not None:
            self._cache[key] = det_compiled
            return {
                "id": rule_id,
                "priority": priority,
                "enabled": True,
                **det_compiled,
            }

        raise CompilationFailedError(f"Failed to compile rule {rule_id}")

    async def compile_ruleset(self, ruleset: dict[str, Any], *, timeout_s: float = 3.5) -> dict[str, Any]:
        """Compile an entire ruleset dict concurrently within timeout_s."""
        deadline = time.monotonic() + timeout_s
        raw_rules = ruleset.get("rules", [])
        tasks = [self.compile_single_rule(r, deadline=deadline) for r in raw_rules]
        try:
            compiled_rules = await asyncio.wait_for(asyncio.gather(*tasks), timeout=timeout_s)
        except asyncio.TimeoutError as exc:
            compiled_rules = []
            for r in raw_rules:
                if not r.get("enabled", True):
                    compiled_rules.append({
                        "id": r["id"],
                        "priority": r["priority"],
                        "enabled": False,
                        "when": {"all": []},
                        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                        "stop": False,
                    })
                else:
                    try:
                        det = compile_rule_deterministic(r["text"])
                        compiled_rules.append({"id": r["id"], "priority": r["priority"], "enabled": True, **det})
                    except Exception as inner_exc:
                        raise CompilationFailedError("Compilation timeout") from (inner_exc or exc)

        return {
            "version": ruleset["version"],
            "default": {
                "decision": ruleset["default"]["decision"],
                "reason": ruleset["default"]["reason"],
            },
            "rules": list(compiled_rules),
        }
