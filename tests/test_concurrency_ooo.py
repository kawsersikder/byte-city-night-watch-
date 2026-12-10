"""Concurrency, idempotency, out-of-order, gap timeout, and session isolation tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import time
import uuid

import httpx

DHAKA_TZ = timezone(timedelta(hours=6))
TS_START = "2026-12-10T22:00:00+06:00"
TS_END = "2026-12-11T04:00:00+06:00"


def _base_url() -> str:
    return os.environ.get("NIGHT_WATCH_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _ts_offset(seconds: int) -> str:
    base = datetime.fromisoformat(TS_START)
    return (base + timedelta(seconds=seconds)).astimezone(DHAKA_TZ).isoformat()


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
    rules: list[dict] | None = None,
    gap_timeout_ms: int = 1500,
    hold_capacity_per_hour: int = 50,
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
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules or [],
            },
        },
    }


def _transfer(
    session_id: str,
    seq: int,
    amount: int,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    ts_sec: int | None = None,
) -> dict:
    ts = _ts_offset(ts_sec if ts_sec is not None else seq * 10)
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-100",
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
        "memo": "test",
    }


async def _test_idempotency_and_conflict(client: httpx.AsyncClient) -> None:
    sid = f"IDEM-{uuid.uuid4().hex[:8]}"
    r1 = await client.post(
        "/decide",
        json=_session_start(sid, [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000}]),
    )
    assert r1.status_code == 200

    ev2 = _transfer(sid, seq=2, amount=2000)
    r2 = await client.post("/decide", json=ev2)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["decision"] == "APPROVE"
    assert body2["balance_after"] == 18000

    # Duplicate before RULES_UPDATE
    r2_dup = await client.post("/decide", json=ev2)
    assert r2_dup.status_code == 200
    assert r2_dup.json() == body2

    # RULES_UPDATE that would decline all transfers >= 1000
    ru = {
        "session_id": sid,
        "seq": 3,
        "type": "RULES_UPDATE",
        "ts": _ts_offset(30),
        "received_at": _ts_offset(30),
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-DEC",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the amount is 1000 Taka or more, then decline it as an account takeover, and don't check any further rules.",
                }
            ],
        },
    }
    r3 = await client.post("/decide", json=ru)
    assert r3.status_code == 200

    # Duplicate AFTER RULES_UPDATE must return exact cached response
    r2_dup_after = await client.post("/decide", json=ev2)
    assert r2_dup_after.status_code == 200
    assert r2_dup_after.json() == body2

    # Same seq with modified amount -> 409 PAYLOAD_MISMATCH
    ev2_conflict = _transfer(sid, seq=2, amount=2001)
    r_conflict = await client.post("/decide", json=ev2_conflict)
    assert r_conflict.status_code == 409
    assert r_conflict.json() == {"error": "PAYLOAD_MISMATCH"}


async def _test_ooo_wave(client: httpx.AsyncClient) -> None:
    sid = f"OOO-{uuid.uuid4().hex[:8]}"
    rules = [
        {
            "id": "R-OUT-CNT",
            "priority": 10,
            "enabled": True,
            "text": "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 2 or more, then hold it for the analysts as mule activity, and don't check any further rules.",
        }
    ]
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            rules=rules,
            gap_timeout_ms=1500,
        ),
    )
    assert r1.status_code == 200

    ev2 = _transfer(sid, seq=2, amount=1000, ts_sec=20)
    ev3 = _transfer(sid, seq=3, amount=1000, ts_sec=40)
    ev4 = _transfer(sid, seq=4, amount=1000, ts_sec=60)

    async def _send(delay: float, ev: dict) -> httpx.Response:
        if delay > 0:
            await asyncio.sleep(delay)
        return await client.post("/decide", json=ev)

    t0 = time.monotonic()
    r4, r3, r2 = await asyncio.gather(
        _send(0.0, ev4),
        _send(0.03, ev3),
        _send(0.06, ev2),
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 8.0, f"OOO wave took too long: {elapsed:.2f}s"

    for r in (r2, r3, r4):
        assert r.status_code == 200, r.text

    b2, b3, b4 = r2.json(), r3.json(), r4.json()
    assert b2["decision"] == "APPROVE"
    assert b2["balance_after"] == 9000
    assert b2["facts"]["f.out_count_10m"] == 0

    assert b3["decision"] == "APPROVE"
    assert b3["balance_after"] == 8000
    assert b3["facts"]["f.out_count_10m"] == 1

    assert b4["decision"] == "HOLD"
    assert b4["reason_codes"] == ["MULE_ACTIVITY"]
    assert b4["matched_rules"] == ["R-OUT-CNT"]
    assert b4["balance_after"] == 7000
    assert b4["facts"]["f.out_count_10m"] == 2


async def _test_gap_timeout_and_stale_seq(client: httpx.AsyncClient) -> None:
    sid = f"GAP-{uuid.uuid4().hex[:8]}"
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            gap_timeout_ms=500,
        ),
    )
    assert r1.status_code == 200

    # Skip seq=2, send seq=3
    t0 = time.monotonic()
    r3 = await client.post("/decide", json=_transfer(sid, seq=3, amount=1000))
    elapsed = time.monotonic() - t0
    assert r3.status_code == 200
    assert elapsed >= 0.4, f"seq=3 should wait ~gap_timeout_ms (500ms), elapsed={elapsed:.3f}s"
    assert r3.json()["decision"] == "APPROVE"
    assert r3.json()["balance_after"] == 9000

    # Send seq=2 late -> 409 STALE_SEQ
    r2_late = await client.post("/decide", json=_transfer(sid, seq=2, amount=1000))
    assert r2_late.status_code == 409
    assert r2_late.json() == {"error": "STALE_SEQ"}


async def _test_concurrency_rush_hour(client: httpx.AsyncClient) -> None:
    sid = f"RUSH-{uuid.uuid4().hex[:8]}"
    r1 = await client.post(
        "/decide",
        json=_session_start(
            sid,
            [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            gap_timeout_ms=1500,
        ),
    )
    assert r1.status_code == 200

    events = [_transfer(sid, seq=s, amount=1000) for s in range(2, 32)]
    responses = await asyncio.gather(*(client.post("/decide", json=ev) for ev in events))
    assert len(responses) == 30

    approves = []
    declines = []
    for resp in responses:
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["balance_after"] >= 0
        if body["decision"] == "APPROVE":
            approves.append(body)
        else:
            assert body["decision"] == "DECLINE"
            assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            declines.append(body)

    assert len(approves) == 10
    assert len(declines) == 20
    assert sorted(b["balance_after"] for b in approves) == [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000]
    assert all(b["balance_after"] == 0 for b in declines)


async def _test_session_isolation(client: httpx.AsyncClient) -> None:
    balances = [1000, 2000, 3000, 4000, 5000]
    sids = [f"ISO-{i}-{uuid.uuid4().hex[:6]}" for i in range(5)]

    await asyncio.gather(
        *(
            client.post(
                "/decide",
                json=_session_start(
                    sid,
                    [{"account_id": "A-1", "customer_id": "C-1", "balance": bal}],
                ),
            )
            for sid, bal in zip(sids, balances)
        )
    )

    seq2_resps = await asyncio.gather(
        *(client.post("/decide", json=_transfer(sid, seq=2, amount=1500)) for sid in sids)
    )
    seq3_resps = await asyncio.gather(
        *(client.post("/decide", json=_transfer(sid, seq=3, amount=500)) for sid in sids)
    )

    # Session 0 had 1000: seq 2 declined INSUFFICIENT_FUNDS, seq 3 approved -> 500
    assert seq2_resps[0].json()["decision"] == "DECLINE"
    assert seq2_resps[0].json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert seq2_resps[0].json()["balance_after"] == 1000
    assert seq3_resps[0].json()["decision"] == "APPROVE"
    assert seq3_resps[0].json()["balance_after"] == 500

    # Sessions 1..4 had 2000..5000: both approved -> [0, 1000, 2000, 3000]
    for i in range(1, 5):
        assert seq2_resps[i].json()["decision"] == "APPROVE"
        assert seq2_resps[i].json()["balance_after"] == balances[i] - 1500
        assert seq3_resps[i].json()["decision"] == "APPROVE"
        assert seq3_resps[i].json()["balance_after"] == balances[i] - 2000


async def _run_all() -> None:
    async with httpx.AsyncClient(base_url=_base_url(), timeout=8.0) as client:
        await _test_idempotency_and_conflict(client)
        await _test_ooo_wave(client)
        await _test_gap_timeout_and_stale_seq(client)
        await _test_concurrency_rush_hour(client)
        await _test_session_isolation(client)


def test_concurrency_ooo_and_isolation() -> None:
    asyncio.run(_run_all())
