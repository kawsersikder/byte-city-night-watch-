"""Bank mechanics, 7-step decision pipeline, hourly Dhaka hold capacity, freezes, and analyst verdicts."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from app.evaluator import evaluate_ruleset
from app.features import MONEY_IN_TYPES, MONEY_OUT_TYPES, parse_ts


@dataclass
class HoldRecord:
    """Open analyst hold reserving funds from an account."""

    seq: int
    account_id: str
    amount: int
    receiver_account_id: str | None = None


def _fmt_fact_val(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _build_explanation(
    decision: str,
    matched_rules: list[str],
    reason_codes: list[str],
    facts: dict[str, Any],
) -> str:
    rule_part = ", ".join(matched_rules) if matched_rules else "default"
    reason_part = ", ".join(reason_codes)
    if facts:
        fact_str = ", ".join(f"{k}={_fmt_fact_val(v)}" for k, v in facts.items())
        return f"{decision} by {rule_part} ({reason_part}); facts: {fact_str}."
    return f"{decision} by {rule_part} ({reason_part})."


class BankLedger:
    """Per-session bank state machine: balances, holds, freezes, fraud payees, and history."""

    def __init__(self, accounts: list[dict[str, Any]], hold_capacity_per_hour: int) -> None:
        self.balances: dict[str, int] = {
            acct["account_id"]: int(acct["balance"]) for acct in accounts
        }
        self.frozen_accounts: set[str] = set()
        self.hold_capacity_per_hour: int = int(hold_capacity_per_hour)
        self.hold_counts_by_hour: dict[tuple[str, int], int] = defaultdict(int)
        self.open_holds: dict[int, HoldRecord] = {}
        self.transfer_payees: dict[int, str] = {}
        self.confirmed_fraud_payees: set[str] = set()
        self.history: list[dict[str, Any]] = []

    def process_event(self, event: dict[str, Any], compiled_ruleset: dict[str, Any]) -> dict[str, Any]:
        """Process one valid, seq-ordered event and return the exact HTTP 200 response body."""
        ev_type = event["type"]
        seq = event["seq"]
        ts_dt = parse_ts(event["ts"])

        ev_stored = dict(event)
        ev_stored["_parsed_ts"] = ts_dt

        # Non-money events
        if ev_type not in MONEY_IN_TYPES and ev_type not in MONEY_OUT_TYPES:
            if ev_type == "ANALYST_VERDICT":
                self._apply_analyst_verdict(event["ref_seq"], event["verdict"])
            self.history.append(ev_stored)
            return {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            }

        account_id = event["account_id"]
        amount = event["amount"]
        if ev_type == "TRANSFER":
            self.transfer_payees[seq] = event["counterparty"]["account_id"]

        # Step 1: Money coming in (always credited, even if frozen; no rules)
        if ev_type in MONEY_IN_TYPES:
            self.balances[account_id] += amount
            self.history.append(ev_stored)
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": self.balances[account_id],
                "explanation": f"APPROVE {ev_type} credit of {amount} Taka to {account_id}.",
            }

        # Step 2: Frozen account check
        if account_id in self.frozen_accounts:
            self.history.append(ev_stored)
            return {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": self.balances[account_id],
                "explanation": f"DECLINE {ev_type}: account {account_id} is frozen (ACCOUNT_FROZEN).",
            }

        # Step 3: Available funds check
        avail = self.balances[account_id]
        if avail < amount:
            self.history.append(ev_stored)
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": avail,
                "explanation": f"DECLINE {ev_type}: insufficient funds ({avail} < {amount}).",
            }

        # Step 4: Rule engine evaluation
        eval_res = evaluate_ruleset(
            compiled_ruleset,
            event,
            available_balance=avail,
            confirmed_fraud_payees=self.confirmed_fraud_payees,
            history=self.history,
        )
        decision = eval_res.decision
        reason_codes = list(eval_res.reason_codes)
        matched_rules = list(eval_res.matched_rules)
        facts = eval_res.facts

        # Step 5: Hourly analyst hold capacity (Dhaka clock)
        if decision == "HOLD":
            hour_key = (ts_dt.date().isoformat(), ts_dt.hour)
            if self.hold_counts_by_hour[hour_key] >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_counts_by_hour[hour_key] += 1

        # Step 6: Freeze action
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and eval_res.freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            self.frozen_accounts.add(account_id)

        # Step 7: Apply money effect & store history
        internal_receiver: str | None = None
        if ev_type == "TRANSFER" and event.get("rail") == "INTERNAL":
            internal_receiver = event["counterparty"]["account_id"]

        if decision == "APPROVE":
            self.balances[account_id] -= amount
            if internal_receiver is not None:
                self.balances[internal_receiver] += amount
        elif decision == "HOLD":
            self.balances[account_id] -= amount
            self.open_holds[seq] = HoldRecord(
                seq=seq,
                account_id=account_id,
                amount=amount,
                receiver_account_id=internal_receiver,
            )

        self.history.append(ev_stored)
        balance_after = self.balances[account_id]

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": balance_after,
            "facts": facts,
            "explanation": _build_explanation(decision, matched_rules, reason_codes, facts),
        }

    def _apply_analyst_verdict(self, ref_seq: int, verdict: str) -> None:
        hold = self.open_holds.pop(ref_seq, None)
        if hold is not None:
            if verdict == "FRAUD":
                self.balances[hold.account_id] += hold.amount
            elif verdict == "LEGIT":
                if hold.receiver_account_id is not None:
                    self.balances[hold.receiver_account_id] += hold.amount

        if verdict == "FRAUD" and ref_seq in self.transfer_payees:
            self.confirmed_fraud_payees.add(self.transfer_payees[ref_seq])
