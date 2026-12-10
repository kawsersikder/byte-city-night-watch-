"""HTTP-level 400 validation error and non-consumption tests for POST /decide."""

from __future__ import annotations

import asyncio
import copy
import os
import uuid

import httpx

TS_START = "2026-12-10T22:00:00+06:00"
TS_END = "2026-12-11T04:00:00+06:00"
TS_EVENT = "2026-12-10T22:10:00+06:00"
TS_RECV = "2026-12-10T22:10:02+06:00"


def _base_url() -> str:
    return os.environ.get("NIGHT_WATCH_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _customer() -> dict:
    return {
        "id": "C-1",
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 2,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _session_start(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": TS_START,
        "received_at": TS_START,
        "config": {
            "night_start": TS_START,
            "night_end": TS_END,
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _valid_transfer(session_id: str, seq: int = 2, **overrides) -> dict:
    ev = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": TS_EVENT,
        "received_at": TS_RECV,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 1000,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-10",
            "bank": "City Bank",
            "name": "Test Payee",
            "first_seen": None,
        },
        "memo": "ok",
    }
    ev.update(overrides)
    return ev


async def _run_http_validation_tests() -> None:
    session_id = f"VAL-HTTP-{uuid.uuid4().hex[:10]}"
    async with httpx.AsyncClient(base_url=_base_url(), timeout=8.0) as client:
        # Start session
        r_start = await client.post("/decide", json=_session_start(session_id))
        assert r_start.status_code == 200, f"SESSION_START failed: {r_start.status_code} {r_start.text}"
        assert r_start.json()["decision"] == "ACK"

        # 1. MALFORMED_JSON
        for raw_body in (b"{broken", b"", b"[]", b'{"a": NaN}'):
            r = await client.post(
                "/decide",
                content=raw_body,
                headers={"Content-Type": "application/json"},
            )
            assert r.status_code == 400, f"Expected 400 for {raw_body!r}, got {r.status_code}"
            assert r.json() == {"error": "MALFORMED_JSON"}

        # 2. MISSING_FIELD
        missing_seq = _valid_transfer(session_id, seq=2)
        del missing_seq["seq"]
        r = await client.post("/decide", json=missing_seq)
        assert r.status_code == 400
        assert r.json() == {"error": "MISSING_FIELD"}

        null_ts = _valid_transfer(session_id, seq=2, ts=None)
        r = await client.post("/decide", json=null_ts)
        assert r.status_code == 400
        assert r.json() == {"error": "MISSING_FIELD"}

        missing_first_seen = _valid_transfer(session_id, seq=2)
        del missing_first_seen["counterparty"]["first_seen"]
        r = await client.post("/decide", json=missing_first_seen)
        assert r.status_code == 400
        assert r.json() == {"error": "MISSING_FIELD"}

        # 3. INVALID_FIELD (also verify seq=2 is NOT consumed!)
        invalid_cases = [
            _valid_transfer(session_id, seq=2, amount=0),
            _valid_transfer(session_id, seq=2, amount=True),
            _valid_transfer(session_id, seq=2, rail="INVALID_RAIL"),
            _valid_transfer(session_id, seq=2, ts="2026-12-10T22:10:00Z"),
        ]
        for bad_ev in invalid_cases:
            r = await client.post("/decide", json=bad_ev)
            assert r.status_code == 400
            assert r.json() == {"error": "INVALID_FIELD"}

        # 4. UNKNOWN_TYPE
        bad_type = _valid_transfer(session_id, seq=2, type="UNKNOWN_EVENT")
        r = await client.post("/decide", json=bad_type)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_TYPE"}

        # 5. UNKNOWN_SESSION
        bad_sess = _valid_transfer(f"NO-SUCH-{uuid.uuid4().hex[:6]}", seq=2)
        r = await client.post("/decide", json=bad_sess)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_SESSION"}

        # 6. UNKNOWN_ACCOUNT
        bad_acct = _valid_transfer(session_id, seq=2, account_id="A-999")
        r = await client.post("/decide", json=bad_acct)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

        bad_internal = copy.deepcopy(_valid_transfer(session_id, seq=2, rail="INTERNAL"))
        bad_internal["counterparty"]["account_id"] = "X-999"
        r = await client.post("/decide", json=bad_internal)
        assert r.status_code == 400
        assert r.json() == {"error": "UNKNOWN_ACCOUNT"}

        # 7. Verify seq=2 was NOT consumed by any of the 400 errors above!
        r_ok = await client.post("/decide", json=_valid_transfer(session_id, seq=2))
        assert r_ok.status_code == 200, f"seq=2 should still be available: {r_ok.status_code} {r_ok.text}"
        body = r_ok.json()
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == 49000


def test_http_validation_and_non_consumption() -> None:
    asyncio.run(_run_http_validation_tests())
