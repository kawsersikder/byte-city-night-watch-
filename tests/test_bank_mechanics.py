"""Bank mechanics tests: money-in, FREEZE, HOLD capacity, INTERNAL transfers, ANALYST_VERDICT."""

from __future__ import annotations

import asyncio
import os
import uuid

import httpx

TS_START = "2026-12-10T22:00:00+06:00"
TS_END = "2026-12-11T04:00:00+06:00"


def _base_url() -> str:
    return os.environ.get("NIGHT_WATCH_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _customer(cust_id: str = "C-1") -> dict:
    return {
        "id": cust_id,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _session_start(
    session_id: str,
    accounts: list[dict],
    rules: list[dict],
    hold_capacity_per_hour: int = 5,
) -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": TS_START,
        "received_at": TS_START,
        "config": {
            "night_start": TS_START,
            "night_end": TS_END,
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": 1500,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules,
            },
        },
    }


def _transfer(
    sid: str,
    seq: int,
    amount: int,
    ts: str,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    rail: str = "NPSB",
    cp_account_id: str = "X-100",
) -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Byte City Bank" if rail == "INTERNAL" else "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
        "memo": "bank test",
    }


async def _test_freeze_and_money_in(client: httpx.AsyncClient) -> None:
    sid = f"FRZ-{uuid.uuid4().hex[:8]}"
    rules = [
        {
            "id": "R-FRZ",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is 5000 Taka or more, then decline it as card testing, freeze the account, and don't check any further rules.",
        }
    ]
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000}],
            rules=rules,
        ),
    )
    assert r1.status_code == 200

    # seq 2: CARD_TXN 5000 triggers DECLINE + FREEZE
    r2 = await client.post(
        "/decide",
        json={
            "session_id": sid,
            "seq": 2,
            "type": "CARD_TXN",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:01+06:00",
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 5000,
            "card_id": "CARD-1",
            "merchant": {"id": "M-1", "category": "ELECTRONICS", "country": "BD"},
            "entry_mode": "ONLINE",
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["decision"] == "DECLINE"
    assert b2["reason_codes"] == ["CARD_TESTING"]
    assert b2["matched_rules"] == ["R-FRZ"]
    assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b2["balance_after"] == 20000

    # seq 3: SALARY_CREDIT credits balance even though frozen
    r3 = await client.post(
        "/decide",
        json={
            "session_id": sid,
            "seq": 3,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:01+06:00",
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 3000,
            "source": "Employer",
        },
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["decision"] == "APPROVE"
    assert b3["reason_codes"] == ["NONE"]
    assert b3["balance_after"] == 23000

    # seq 4: REMITTANCE_IN credits balance even though frozen
    r4 = await client.post(
        "/decide",
        json={
            "session_id": sid,
            "seq": 4,
            "type": "REMITTANCE_IN",
            "ts": "2026-12-10T22:15:00+06:00",
            "received_at": "2026-12-10T22:15:01+06:00",
            "customer": _customer(),
            "account_id": "A-1",
            "amount": 2000,
            "source_country": "AE",
        },
    )
    assert r4.status_code == 200
    b4 = r4.json()
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["NONE"]
    assert b4["balance_after"] == 25000

    # seq 5: Subsequent money-out event is permanently DECLINED as ACCOUNT_FROZEN
    r5 = await client.post(
        "/decide",
        json=_transfer(sid, seq=5, amount=100, ts="2026-12-10T22:20:00+06:00"),
    )
    assert r5.status_code == 200
    b5 = r5.json()
    assert b5["decision"] == "DECLINE"
    assert b5["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b5["matched_rules"] == []
    assert b5["actions"] == []
    assert b5["balance_after"] == 25000


async def _test_hold_capacity_per_hour(client: httpx.AsyncClient) -> None:
    sid = f"HCAP-{uuid.uuid4().hex[:8]}"
    rules = [
        {
            "id": "R-HOLD",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is 1000 Taka or more, then hold it for the analysts as a social engineering scam, and don't check any further rules.",
        }
    ]
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            rules=rules,
            hold_capacity_per_hour=2,
        ),
    )
    assert r1.status_code == 200

    # 1st and 2nd HOLD in hour 22
    r2 = await client.post("/decide", json=_transfer(sid, seq=2, amount=1000, ts="2026-12-10T22:10:00+06:00"))
    r3 = await client.post("/decide", json=_transfer(sid, seq=3, amount=1000, ts="2026-12-10T22:45:00+06:00"))
    for r in (r2, r3):
        b = r.json()
        assert b["decision"] == "HOLD"
        assert b["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
        assert b["matched_rules"] == ["R-HOLD"]

    # 3rd HOLD in hour 22 -> converts to APPROVE with HOLD_CAPACITY_EXCEEDED, keeping matched_rules
    r4 = await client.post("/decide", json=_transfer(sid, seq=4, amount=1000, ts="2026-12-10T22:59:59+06:00"))
    b4 = r4.json()
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["actions"] == []
    assert b4["balance_after"] == 47000

    # 1st HOLD in hour 23 -> succeeds as HOLD again
    r5 = await client.post("/decide", json=_transfer(sid, seq=5, amount=1000, ts="2026-12-10T23:00:00+06:00"))
    b5 = r5.json()
    assert b5["decision"] == "HOLD"
    assert b5["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
    assert b5["matched_rules"] == ["R-HOLD"]
    assert b5["balance_after"] == 46000


async def _test_internal_transfer_and_analyst_verdicts(client: httpx.AsyncClient) -> None:
    sid = f"VERD-{uuid.uuid4().hex[:8]}"
    rules = [
        {
            "id": "R-CF",
            "priority": 10,
            "enabled": True,
            "text": "If whether the bank's analysts have confirmed this payee as a fraudster is true, then decline it as mule activity, and don't check any further rules.",
        },
        {
            "id": "R-HOLD",
            "priority": 20,
            "enabled": True,
            "text": "If the amount is 2000 Taka or more, then hold it for the analysts as an account takeover, and don't check any further rules.",
        },
    ]
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
            ],
            rules=rules,
            hold_capacity_per_hour=10,
        ),
    )
    assert r1.status_code == 200

    # seq 2: Approved INTERNAL transfer A-1 -> A-2 (500) credits A-2 immediately
    r2 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=2, amount=500, ts="2026-12-10T22:05:00+06:00",
            account_id="A-1", customer_id="C-1", rail="INTERNAL", cp_account_id="A-2",
        ),
    )
    assert r2.json()["decision"] == "APPROVE"
    assert r2.json()["balance_after"] == 9500

    # seq 3: A-2 can spend 1500 right away (1000 + 500)
    r3 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=3, amount=1500, ts="2026-12-10T22:06:00+06:00",
            account_id="A-2", customer_id="C-2", rail="NPSB", cp_account_id="X-1",
        ),
    )
    assert r3.json()["decision"] == "APPROVE"
    assert r3.json()["balance_after"] == 0

    # seq 4: Held INTERNAL transfer A-1 -> A-2 (3000) does NOT credit A-2 yet
    r4 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=4, amount=3000, ts="2026-12-10T22:07:00+06:00",
            account_id="A-1", customer_id="C-1", rail="INTERNAL", cp_account_id="A-2",
        ),
    )
    assert r4.json()["decision"] == "HOLD"
    assert r4.json()["balance_after"] == 6500

    # seq 5: A-2 still has 0 available -> INSUFFICIENT_FUNDS
    r5 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=5, amount=500, ts="2026-12-10T22:08:00+06:00",
            account_id="A-2", customer_id="C-2", rail="NPSB", cp_account_id="X-1",
        ),
    )
    assert r5.json()["decision"] == "DECLINE"
    assert r5.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert r5.json()["balance_after"] == 0

    # seq 6: ANALYST_VERDICT LEGIT for seq 4 -> credits A-2 with 3000
    r6 = await client.post(
        "/decide",
        json={
            "session_id": sid,
            "seq": 6,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:09:00+06:00",
            "received_at": "2026-12-10T22:09:00+06:00",
            "ref_seq": 4,
            "verdict": "LEGIT",
        },
    )
    assert r6.status_code == 200
    assert r6.json()["decision"] == "ACK"

    # seq 7: A-2 spends 1000 -> approved with balance_after == 2000
    r7 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=7, amount=1000, ts="2026-12-10T22:10:00+06:00",
            account_id="A-2", customer_id="C-2", rail="NPSB", cp_account_id="X-1",
        ),
    )
    assert r7.json()["decision"] == "APPROVE"
    assert r7.json()["balance_after"] == 2000

    # seq 8: Held transfer A-1 -> X-FRAUD (2500)
    r8 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=8, amount=2500, ts="2026-12-10T22:11:00+06:00",
            account_id="A-1", customer_id="C-1", rail="NPSB", cp_account_id="X-FRAUD",
        ),
    )
    assert r8.json()["decision"] == "HOLD"
    assert r8.json()["balance_after"] == 4000

    # seq 9: ANALYST_VERDICT FRAUD for seq 8 -> releases A-1's 2500 hold & marks X-FRAUD
    r9 = await client.post(
        "/decide",
        json={
            "session_id": sid,
            "seq": 9,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:12:00+06:00",
            "received_at": "2026-12-10T22:12:00+06:00",
            "ref_seq": 8,
            "verdict": "FRAUD",
        },
    )
    assert r9.status_code == 200
    assert r9.json()["decision"] == "ACK"

    # seq 10: Transfer to X-FRAUD (500) hits R-CF (confirmed_fraud=True) & sees released balance 6500
    r10 = await client.post(
        "/decide",
        json=_transfer(
            sid, seq=10, amount=500, ts="2026-12-10T22:13:00+06:00",
            account_id="A-1", customer_id="C-1", rail="NPSB", cp_account_id="X-FRAUD",
        ),
    )
    b10 = r10.json()
    assert b10["decision"] == "DECLINE"
    assert b10["reason_codes"] == ["MULE_ACTIVITY"]
    assert b10["matched_rules"] == ["R-CF"]
    assert b10["facts"]["counterparty.confirmed_fraud"] is True
    assert b10["balance_after"] == 6500


async def _run_all() -> None:
    async with httpx.AsyncClient(base_url=_base_url(), timeout=8.0) as client:
        await _test_freeze_and_money_in(client)
        await _test_hold_capacity_per_hour(client)
        await _test_internal_transfer_and_analyst_verdicts(client)


def test_bank_mechanics() -> None:
    asyncio.run(_run_all())
