"""Strict-typed rule condition evaluator, fact collector, and ruleset executor."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any

from app.features import ALL_GRADED_FACT_NAMES, MISSING, compute_fact


def _normalize_scalar(v: Any) -> Any:
    """Convert integral floats to int while keeping bools strictly distinct."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def is_strict_int(v: Any) -> bool:
    """Return True only for integers (excluding booleans), normalizing whole floats."""
    v = _normalize_scalar(v)
    return isinstance(v, int) and not isinstance(v, bool)


def strict_json_type_matches(a: Any, b: Any) -> bool:
    """Return True when two JSON scalar values share the exact same JSON type."""
    a = _normalize_scalar(a)
    b = _normalize_scalar(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if isinstance(a, int) and isinstance(b, int):
        return True
    if isinstance(a, str) and isinstance(b, str):
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return type(a) is type(b)
    return False


def strict_json_eq(a: Any, b: Any) -> bool:
    """Compare two values with strict JSON type equality."""
    a = _normalize_scalar(a)
    b = _normalize_scalar(b)
    return strict_json_type_matches(a, b) and a == b


def _norm_str(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val: Any, op: str, target: Any) -> bool:
    """Evaluate a single leaf comparison following Rule Language §1.4."""
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None

    if fact_val is MISSING or fact_val is None:
        return False

    fact_val = _normalize_scalar(fact_val)

    if op == "eq":
        return strict_json_eq(fact_val, target)

    if op == "neq":
        norm_t = _normalize_scalar(target)
        if not strict_json_type_matches(fact_val, norm_t):
            return False
        return fact_val != norm_t

    if op in ("gt", "gte", "lt", "lte"):
        if not is_strict_int(fact_val) or not is_strict_int(target):
            return False
        fv = _normalize_scalar(fact_val)
        tv = _normalize_scalar(target)
        if op == "gt":
            return fv > tv
        if op == "gte":
            return fv >= tv
        if op == "lt":
            return fv < tv
        return fv <= tv

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(strict_json_eq(fact_val, item) for item in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(strict_json_eq(fact_val, item) for item in target)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target, list):
            return False
        norm_fact = _norm_str(fact_val)
        for item in target:
            if isinstance(item, str) and _norm_str(item) in norm_fact:
                return True
        return False

    return False


def eval_condition(node: dict[str, Any], fact_cache: dict[str, Any]) -> bool:
    """Recursively evaluate a compiled condition AST node."""
    if "all" in node:
        return all(eval_condition(child, fact_cache) for child in node["all"])
    if "any" in node:
        return any(eval_condition(child, fact_cache) for child in node["any"])
    if "not" in node:
        return not eval_condition(node["not"], fact_cache)
    if "fact" in node:
        fact_name = node["fact"]
        fact_val = fact_cache.get(fact_name, MISSING)
        return eval_leaf(fact_val, node["op"], node.get("value"))
    return False


def extract_all_fact_names(node: dict[str, Any], out: list[str] | None = None) -> list[str]:
    """Collect all fact keywords referenced inside a condition AST in traversal order."""
    if out is None:
        out = []
    if "all" in node:
        for child in node["all"]:
            extract_all_fact_names(child, out)
    elif "any" in node:
        for child in node["any"]:
            extract_all_fact_names(child, out)
    elif "not" in node:
        extract_all_fact_names(node["not"], out)
    elif "fact" in node:
        out.append(node["fact"])
    return out


def collect_referenced_facts(compiled_ruleset: dict[str, Any]) -> list[str]:
    """Return ordered unique graded fact/feature names read by enabled rules."""
    seen: set[str] = set()
    ordered: list[str] = []
    for rule in compiled_ruleset.get("rules", []):
        if not rule.get("enabled", True):
            continue
        for name in extract_all_fact_names(rule["when"]):
            if name in ALL_GRADED_FACT_NAMES and name not in seen:
                seen.add(name)
                ordered.append(name)
    return ordered


def _collect_all_eval_facts(compiled_ruleset: dict[str, Any]) -> list[str]:
    """Return all unique fact names (including event.*) referenced by enabled rules."""
    seen: set[str] = set()
    ordered: list[str] = []
    for rule in compiled_ruleset.get("rules", []):
        if not rule.get("enabled", True):
            continue
        for name in extract_all_fact_names(rule["when"]):
            if name not in seen:
                seen.add(name)
                ordered.append(name)
    return ordered


@dataclass
class EvalResult:
    """Result of evaluating a compiled ruleset against a single money-out event."""

    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts: dict[str, Any]


_DECISION_RANK = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def evaluate_ruleset(
    compiled_ruleset: dict[str, Any],
    event: dict[str, Any],
    *,
    available_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[dict[str, Any]],
) -> EvalResult:
    """Evaluate all enabled rules in priority order and produce decision + graded facts."""
    enabled_rules = [r for r in compiled_ruleset.get("rules", []) if r.get("enabled", True)]
    enabled_rules.sort(key=lambda r: (r["priority"], r["id"]))

    all_names = _collect_all_eval_facts(compiled_ruleset)
    fact_cache: dict[str, Any] = {}
    for name in all_names:
        fact_cache[name] = compute_fact(
            name,
            event,
            available_balance=available_balance,
            confirmed_fraud_payees=confirmed_fraud_payees,
            history=history,
        )

    graded_facts: dict[str, Any] = {}
    for name in all_names:
        if name in ALL_GRADED_FACT_NAMES:
            val = fact_cache[name]
            graded_facts[name] = None if val is MISSING else val

    matched_rules_objs: list[dict[str, Any]] = []
    for rule in enabled_rules:
        if eval_condition(rule["when"], fact_cache):
            matched_rules_objs.append(rule)
            if rule.get("stop"):
                break

    if not matched_rules_objs:
        default_cfg = compiled_ruleset["default"]
        return EvalResult(
            decision=default_cfg["decision"],
            reason_codes=[default_cfg["reason"]],
            matched_rules=[],
            freeze=False,
            facts=graded_facts,
        )

    matched_ids = [r["id"] for r in matched_rules_objs]
    best_decision = max(
        (r["then"]["decision"] for r in matched_rules_objs),
        key=lambda d: _DECISION_RANK[d],
    )

    reasons: list[str] = []
    seen_reasons: set[str] = set()
    for r in matched_rules_objs:
        if r["then"]["decision"] != best_decision:
            continue
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in seen_reasons:
            seen_reasons.add(rc)
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]

    freeze = best_decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and bool(r["then"].get("freeze", False))
        for r in matched_rules_objs
    )

    return EvalResult(
        decision=best_decision,
        reason_codes=reasons,
        matched_rules=matched_ids,
        freeze=freeze,
        facts=graded_facts,
    )
