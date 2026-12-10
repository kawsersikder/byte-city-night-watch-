"""Self-contained regression suite for Night Watch."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.compiler import compile_rule_deterministic, verify_compiled_rule
from app.evaluator import evaluate_ruleset
from app.features import ALL_KNOWN_KEYWORDS, MISSING, compute_builtin_fact
from app.main import app


def test_health_endpoint() -> None:
    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            assert resp.json() == {"status": "ok"}

    asyncio.run(_run())


def test_all_93_keywords_compile() -> None:
    cases = {
        "event.type": "the type of event is equal to a transfer",
        "event.amount": "the amount in whole Taka equals 5000",
        "event.account_id": 'the customer\'s own account at the bank is "A-1"',
        "event.customer.id": 'the customer\'s ID equals "C-1"',
        "event.customer.segment": "the customer segment is elderly customers",
        "event.customer.age_band": "the customer is aged 60 or more",
        "event.customer.account_age_days": "days since the customer's account was opened is 30 or more",
        "event.customer.last_active_days": "days since the customer was last active before tonight is 14 or more",
        "event.customer.avg_monthly_out": "the customer's average monthly outgoing amount in Taka is 10000 or more",
        "event.customer.home_geo": 'the customer\'s usual city or district is "Dhaka"',
        "event.geo": 'where this event was made is "Chattogram"',
        "event.device_id": 'the device used is "D-1"',
        "event.rail": "the transfer rail is RTGS",
        "event.memo": 'free text the customer wrote on this transfer is "gift"',
        "event.counterparty.account_id": 'the payee\'s account is "P-1"',
        "event.counterparty.bank": 'the payee\'s bank is "B-1"',
        "event.counterparty.name": 'the payee\'s name is "Karim"',
        "event.counterparty.first_seen": 'the date this customer first paid this payee is "2026-01-01"',
        "event.agent_id": 'the MFS agent who paid the cash out is "AG-1"',
        "event.card_id": 'the card used is "CARD-1"',
        "event.merchant.id": 'the merchant is "M-1"',
        "event.merchant.category": 'what the merchant sells is "GROCERY"',
        "event.merchant.country": 'the merchant\'s country is "BD"',
        "event.entry_mode": "how the card was used is ONLINE",
        "event.biller_category": 'what kind of bill is "ELECTRICITY"',
        "event.source": 'who paid the salary is "ACME"',
        "event.source_country": 'where the remittance came from is "AE"',
        "event.success": "whether the login worked is true",
        "event.old_device_id": 'the device before the change is "D-old"',
        "event.new_device_id": 'the device after the change is "D-new"',
        "event.method": 'how the password was reset is "SMS_OTP"',
        "event.beneficiary.account_id": 'the account saved as a payee is "B-1"',
        "event.beneficiary.bank": 'the saved payee\'s bank is "DBBL"',
        "event.beneficiary.name": 'the saved payee\'s name is "Rahim"',
        "event.ref_seq": "the seq of the earlier event the verdict is about is 5",
        "event.verdict": "the verdict is FRAUD",
        "account.balance": "what the customer could still spend from the account just before this event is 5000 or less",
        "txn.hour": "the hour a clock in Dhaka showed when the event happened is 23 or more",
        "txn.geo_is_home": "whether geo is customer's home_geo is true",
        "txn.amount_pct_of_monthly_avg": "the amount as a percent of the customer's average monthly outgoing amount, rounded down is 300 or more",
        "counterparty.is_new": "whether this is a transfer to a payee this customer has never paid before is true",
        "counterparty.first_seen_days": "how many days ago, counted on a calendar in Dhaka, the customer first paid this payee is 7 or less",
        "counterparty.confirmed_fraud": "whether the bank's analysts have confirmed this payee as a fraudster is true",
        "counterparty.mins_since_beneficiary_add": "minutes since this customer last added this payee as a beneficiary is 30 or less",
        "f.agents_90m": "the number of different MFS agents among earlier MFS cash-outs of the same account in the 90 minutes before this event, counting this event, is 2 or more",
        "f.bills_20m": "the number of earlier bill payments of the same account in the 20 minutes before this event is 3 or more",
        "f.card_30m": "the number of earlier card payments of the same card in the 30 minutes before this event is 3 or more",
        "f.card_cnt_5m": "the number of earlier card payments of the same card in the 5 minutes before this event is 3 or more",
        "f.card_count_10m": "the number of earlier card payments of the same card in the 10 minutes before this event is 3 or more",
        "f.card_max_120m": "the largest amount among earlier card payments of the same card in the 120 minutes before this event, with the current event also counting, is 20000 Taka or more",
        "f.card_max_30m": "the largest amount among earlier card payments of the same card in the 30 minutes before this event is 500 Taka or less",
        "f.card_txn_15m": "the number of earlier card payments of the same card in the 15 minutes before this event is 3 or more",
        "f.cash_count_60m": "the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is 2 or more",
        "f.cash_max_45m": "the largest amount among earlier MFS cash-outs of the same account in the 45 minutes before this event is 5000 or more",
        "f.cashouts_10m": "the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is 2 or more",
        "f.cp_senders_30m": "the number of different accounts among earlier transfers to this payee account in the 30 minutes before this event, counting this one, is 2 or more",
        "f.cust_amt_60m": "the total amount over earlier transfers or logins of the same customer in the 60 minutes before this event is 50000 Taka or more",
        "f.dev_big_60m": "the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 minutes before this event is 2 or more",
        "f.dev_fail_30m": "the number of earlier failed logins of the same device in the 30 minutes before this event is 3 or more",
        "f.dev_people_60m": "the number of different customers who logged in or made transfers on the same device in the 60 minutes before this event is 2 or more",
        "f.devices_60m": "the number of different devices among earlier logins of the same customer in the 60 minutes before this event is 2 or more",
        "f.failed_25m": "the number of earlier failed logins of the same customer in the 25 minutes before this event is 4 or more",
        "f.failed_logins_20m": "the number of earlier failed logins of the same customer in the 20 minutes before this event is 3 or more",
        "f.failed_logins_30m": "the number of earlier failed logins of the same customer in the 30 minutes before this event is 3 or more",
        "f.failed_logins_45m": "the number of earlier failed logins of the same customer in the 45 minutes before this event is 2 or more",
        "f.failed_logins_60m": "the number of earlier failed logins of the same customer in the 60 minutes before this event is 3 or more",
        "f.last_memo": 'the memo of the latest earlier transfer of the same account is "test"',
        "f.last_out_memo": 'the memo of the latest earlier transfer or MFS cash-out of the same account is "test"',
        "f.last_reset_method": 'the method of the latest earlier password reset of the same customer is "SMS_OTP"',
        "f.mins_since_device_change": "minutes since the latest earlier device change of the same customer is 60 or less",
        "f.mins_since_fail": "minutes since the latest earlier failed login of the same customer is 10 or less",
        "f.mins_since_login": "minutes since the latest earlier successful login of the same customer is 10 or less",
        "f.mins_since_out": "minutes since the latest earlier outgoing payment (transfers, MFS cash-outs, card payments or bill payments) of the same account is 10 or less",
        "f.mins_since_reset": "minutes since the latest earlier password reset of the same customer is 60 or less",
        "f.mins_since_sim_swap": "minutes since the latest earlier SIM swap of the same customer is 60 or less",
        "f.new_device": 'the new device of the latest earlier device change of the same customer is "D-9"',
        "f.out_cnt_60m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 3 or more",
        "f.out_count_10m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 10 minutes before this event is 3 or more",
        "f.out_count_15m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 3 or more",
        "f.out_count_20m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 20 minutes before this event is 3 or more",
        "f.out_count_25m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 25 minutes before this event is 3 or more",
        "f.out_count_30m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 3 or more",
        "f.out_new_sum_90m": "the total amount of earlier transfers of the same account to payees never paid before in the 90 minutes before this event is 1000 Taka or more",
        "f.out_sum_15m": "the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 50000 Taka or more",
        "f.out_sum_30m": "the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 50000 Taka or more",
        "f.out_sum_30m_inc": "the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event, counting this event, is 50000 Taka or more",
        "f.out_sum_60m": "the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 50000 Taka or more",
        "f.out_sum_90m": "the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 90 minutes before this event is 50000 Taka or more",
        "f.payers_60m": "the number of different accounts among earlier transfers to this payee account in the 60 minutes before this event is 3 or more",
        "f.senders_15m": "the number of different accounts among earlier transfers to this payee account in the 15 minutes before this event, counting this one, is 2 or more",
        "f.senders_to_cp_60m": "the number of different accounts among earlier transfers to this payee account in the 60 minutes before this event, counting this one, is 3 or more",
        "f.small_card_10m": "the number of earlier card payments of at most 100 Taka of the same card in the 10 minutes before this event is 3 or more",
        "f.tr_max_60m": "the largest amount among earlier transfers of the same account in the 60 minutes before this event is 20000 Taka or more",
    }
    assert ALL_KNOWN_KEYWORDS == set(cases.keys())
    for kw, phrase in cases.items():
        compiled = compile_rule_deterministic(
            f"If {phrase}, hold it for the analysts as mule activity, and keep checking the rest."
        )
        hard, soft = verify_compiled_rule(
            f"If {phrase}, hold it for the analysts as mule activity, and keep checking the rest.",
            compiled,
        )
        assert not hard, f"{kw}: {hard}"
        assert compiled["when"].get("fact") == kw, f"{kw}: got {compiled['when']} (soft={soft})"


def test_compiler_edge_cases_and_lists() -> None:
    # 1. "holding it for the analysts..."
    r1 = compile_rule_deterministic(
        "If the amount is 50000 Taka or more, holding it for the analysts as mule activity, and keep checking the rest."
    )
    assert r1 == {
        "when": {"fact": "event.amount", "op": "gte", "value": 50000},
        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
        "stop": False,
    }

    # 2. ", the current event does not count,"
    r2 = compile_rule_deterministic(
        "If the total amount of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
        "of the same account in the 30 minutes before this one, the current event does not count, is 50000 Taka or more, "
        "decline it as mule activity and freeze the account, and don't check any further rules."
    )
    assert r2["when"] == {"fact": "f.out_sum_30m", "op": "gte", "value": 50000}
    assert r2["then"] == {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True}
    assert r2["stop"] is True

    # 3. Embedded count before bill payments / cash-outs / logins
    r3 = compile_rule_deterministic(
        "If the account made 20 or more bill payments in the 20 minutes before this event, "
        "hold it for the analysts as card testing, and keep checking the rest."
    )
    assert r3["when"] == {"fact": "f.bills_20m", "op": "gte", "value": 20}

    # 4. "the payee is someone this customer has never paid before"
    r4 = compile_rule_deterministic(
        "If the payee is someone this customer has never paid before, "
        "hold it for the analysts as an account takeover, and keep checking the rest."
    )
    assert r4["when"] == {"fact": "counterparty.is_new", "op": "eq", "value": True}

    # 5. Multi-element lists (quotes, enums, mixed numbers/strings, empty contains_any)
    r5 = compile_rule_deterministic(
        'If the merchant\'s country is one of these: "BD", "IN", "PK" and the customer is elderly and aged 60 or more, '
        "it must be declined as dormant reactivation, with the account frozen. Then keep checking the rest."
    )
    assert r5["when"] == {
        "all": [
            {"fact": "event.merchant.country", "op": "in", "value": ["BD", "IN", "PK"]},
            {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
            {"fact": "event.customer.age_band", "op": "eq", "value": "60+"},
        ]
    }
    assert r5["then"] == {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True}
    assert r5["stop"] is False

    r6 = compile_rule_deterministic(
        "If it is not the case that both the amount is at least 50000 Taka and "
        "the memo contains any of an empty list of values, which is never true, "
        "then approve it with no fraud reason, and don't check any further rules."
    )
    assert r6["when"] == {
        "not": {
            "all": [
                {"fact": "event.amount", "op": "gte", "value": 50000},
                {"fact": "event.memo", "op": "contains_any", "value": []},
            ]
        }
    }
    assert r6["stop"] is True


def test_geo_is_home_ignores_unlisted_fields() -> None:
    ev = {
        "session_id": "S-1",
        "seq": 2,
        "type": "CARD_TXN",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
            "account_age_days": 100,
            "last_active_days": 1,
        },
        "account_id": "A-1",
        "amount": 500,
        "card_id": "CARD-1",
        "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
        "entry_mode": "POS",
        "geo": "Dhaka",  # Unlisted on CARD_TXN per spec
    }
    assert compute_builtin_fact("txn.geo_is_home", ev) is MISSING


def test_night_0_replay_and_validation() -> None:
    cust = {
        "id": "C-113",
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
        "account_age_days": 1460,
        "last_active_days": 1,
    }
    d1 = {
        "session_id": "TEST-N0",
        "seq": 1,
        "received_at": "2026-12-10T22:30:00+06:00",
        "ts": "2026-12-10T22:30:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-ATO-02",
                        "priority": 10,
                        "enabled": True,
                        "text": (
                            "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
                            "they have never paid before, and on top of both of those either the amount is 50000 Taka or more "
                            "or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, "
                            "card payments or bill payments) in the 10 minutes before this one, then decline it as an "
                            "account takeover, freeze the account, and don't check any further rules."
                        ),
                    }
                ],
            },
        },
    }
    d2 = {
        "session_id": "TEST-N0",
        "seq": 2,
        "received_at": "2026-12-10T22:40:02+06:00",
        "ts": "2026-12-10T22:40:00+06:00",
        "type": "LOGIN",
        "customer": cust,
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "success": False,
    }
    d3 = {**d2, "seq": 3, "received_at": "2026-12-10T23:06:10+06:00", "ts": "2026-12-10T23:03:00+06:00"}
    d4 = {
        "session_id": "TEST-N0",
        "seq": 4,
        "received_at": "2026-12-10T23:05:04+06:00",
        "ts": "2026-12-10T23:05:00+06:00",
        "type": "SIM_SWAP",
        "customer": cust,
    }
    d5 = {
        "session_id": "TEST-N0",
        "seq": 5,
        "received_at": "2026-12-10T23:10:00+06:00",
        "ts": "2026-12-10T23:10:00+06:00",
        "type": "RULES_UPDATE",
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "Decline it as an account takeover and freeze the account when three things come together: "
                        "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee "
                        "this customer has never paid before, and either the amount is at least 50000 Taka or this "
                        "account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or "
                        "bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
                    ),
                },
                {
                    "id": "R-ATO-03",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
                        "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account "
                        "takeover, and keep checking the rest."
                    ),
                },
            ],
        },
    }
    d6 = {
        "session_id": "TEST-N0",
        "seq": 6,
        "received_at": "2026-12-10T23:20:03+06:00",
        "ts": "2026-12-10T23:20:00+06:00",
        "type": "TRANSFER",
        "customer": cust,
        "account_id": "A-113",
        "rail": "NPSB",
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-771", "bank": "Eastern Bank", "name": "Rakib Traders", "first_seen": None},
        "amount": 15000,
        "memo": "invest bonus",
    }
    d7 = {
        "session_id": "TEST-N0",
        "seq": 7,
        "received_at": "2026-12-10T23:30:00+06:00",
        "ts": "2026-12-10T23:30:00+06:00",
        "type": "SESSION_END",
    }

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Validation checks: NaN, UTF-16, UNKNOWN_SESSION, UNKNOWN_TYPE
            r_nan = await client.post("/decide", content=b'{"seq": NaN}')
            assert r_nan.status_code == 400 and r_nan.json() == {"error": "MALFORMED_JSON"}

            r_utf16 = await client.post("/decide", content=json.dumps(d2).encode("utf-16"))
            assert r_utf16.status_code == 400 and r_utf16.json() == {"error": "MALFORMED_JSON"}

            r_unk = await client.post("/decide", json={**d2, "session_id": "NOPE"})
            assert r_unk.status_code == 400 and r_unk.json() == {"error": "UNKNOWN_SESSION"}

            # Night 0 replay with OOO [4, 3]
            assert (await client.post("/decide", json=d1)).status_code == 200
            assert (await client.post("/decide", json=d2)).status_code == 200

            async def _send_d4_then_d3():
                t4 = asyncio.create_task(client.post("/decide", json=d4))
                await asyncio.sleep(0.05)
                t3 = asyncio.create_task(client.post("/decide", json=d3))
                return await asyncio.gather(t4, t3)

            r4, r3 = await _send_d4_then_d3()
            assert r4.status_code == 200 and r3.status_code == 200

            assert (await client.post("/decide", json=d5)).status_code == 200
            r6 = await client.post("/decide", json=d6)
            assert r6.status_code == 200
            body6 = r6.json()
            assert body6["decision"] == "HOLD"
            assert body6["reason_codes"] == ["ACCOUNT_TAKEOVER"]
            assert body6["matched_rules"] == ["R-ATO-03"]
            assert body6["balance_after"] == 65000
            assert body6["facts"] == {
                "f.mins_since_sim_swap": 15,
                "counterparty.is_new": True,
                "f.out_count_10m": 0,
                "f.failed_logins_45m": 2,
            }

            assert (await client.post("/decide", json=d7)).status_code == 200

            # Idempotent retry ignoring received_at vs 409 PAYLOAD_MISMATCH
            d6_retry = {**d6, "received_at": "2026-12-10T23:25:00+06:00"}
            assert (await client.post("/decide", json=d6_retry)).json() == body6

            d6_mismatch = {**d6, "amount": 15001}
            r_mm = await client.post("/decide", json=d6_mismatch)
            assert r_mm.status_code == 409 and r_mm.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(_run())


def test_multi_rule_winning_decision_reason_codes() -> None:
    event = {
        "session_id": "S-PREC",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 5000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
    }
    cond = {"fact": "event.amount", "op": "gte", "value": 1000}

    # Case 1: HOLD + DECLINE -> DECLINE wins; reason_codes keeps only DECLINE's reason
    rs1 = {
        "version": "V1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-1", "priority": 10, "enabled": True, "when": cond, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
            {"id": "R-2", "priority": 20, "enabled": True, "when": cond, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
        ],
    }
    res1 = evaluate_ruleset(rs1, event, available_balance=10000, confirmed_fraud_payees=set(), history=[])
    assert res1.decision == "DECLINE"
    assert res1.matched_rules == ["R-1", "R-2"]
    assert res1.reason_codes == ["MULE_ACTIVITY"]

    # Case 2: HOLD (ACCOUNT_TAKEOVER) + DECLINE (NONE) -> DECLINE wins; reason_codes is ["NONE"]
    rs2 = {
        "version": "V2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-1", "priority": 10, "enabled": True, "when": cond, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
            {"id": "R-2", "priority": 20, "enabled": True, "when": cond, "then": {"decision": "DECLINE", "reason": "NONE", "freeze": False}, "stop": False},
        ],
    }
    res2 = evaluate_ruleset(rs2, event, available_balance=10000, confirmed_fraud_payees=set(), history=[])
    assert res2.decision == "DECLINE"
    assert res2.matched_rules == ["R-1", "R-2"]
    assert res2.reason_codes == ["NONE"]

    # Case 3: HOLD + two DECLINE rules -> reason_codes keeps both DECLINE reasons in rule order
    rs3 = {
        "version": "V3",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-1", "priority": 10, "enabled": True, "when": cond, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
            {"id": "R-2", "priority": 20, "enabled": True, "when": cond, "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False},
            {"id": "R-3", "priority": 30, "enabled": True, "when": cond, "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False}, "stop": False},
        ],
    }
    res3 = evaluate_ruleset(rs3, event, available_balance=10000, confirmed_fraud_payees=set(), history=[])
    assert res3.decision == "DECLINE"
    assert res3.matched_rules == ["R-1", "R-2", "R-3"]
    assert res3.reason_codes == ["MULE_ACTIVITY", "CARD_TESTING"]
