"""Replay Night_Watch_Night_0.json (P-03) against POST /decide."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import uuid

import httpx


def _base_url() -> str:
    return os.environ.get("NIGHT_WATCH_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _find_night0_path() -> Path:
    candidates = [
        os.environ.get("NIGHT0_PATH", ""),
        str(Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"),
        str(Path(__file__).resolve().parents[2] / "problem_set" / "Night_Watch_Night_0.json"),
        "problem_set/Night_Watch_Night_0.json",
        "../problem_set/Night_Watch_Night_0.json",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand)
    raise FileNotFoundError(
        "Could not locate Night_Watch_Night_0.json. Set NIGHT0_PATH or place it in problem_set/."
    )


def _assert_delivery_response(delivery: dict, resp: httpx.Response) -> None:
    expected_status = delivery["status"]
    expected_body = delivery["body"]
    seq = delivery["event"]["seq"]

    assert resp.status_code == expected_status, (
        f"seq={seq}: expected HTTP {expected_status}, got {resp.status_code}: {resp.text}"
    )
    actual = resp.json()

    assert actual.get("decision") == expected_body["decision"], f"seq={seq} decision mismatch: {actual}"
    assert actual.get("reason_codes") == expected_body["reason_codes"], (
        f"seq={seq} reason_codes mismatch: {actual}"
    )
    assert actual.get("matched_rules") == expected_body["matched_rules"], (
        f"seq={seq} matched_rules mismatch: {actual}"
    )
    assert actual.get("actions") == expected_body["actions"], f"seq={seq} actions mismatch: {actual}"

    if "balance_after" in expected_body:
        assert actual.get("balance_after") == expected_body["balance_after"], (
            f"seq={seq} balance_after mismatch: {actual}"
        )

    if "facts" in expected_body:
        actual_facts = actual.get("facts")
        assert isinstance(actual_facts, dict), f"seq={seq} missing facts dict: {actual}"
        for key, expected_val in expected_body["facts"].items():
            assert key in actual_facts, f"seq={seq} missing fact {key!r} in {actual_facts}"
            assert actual_facts[key] == expected_val, (
                f"seq={seq} fact {key!r}: expected {expected_val!r}, got {actual_facts[key]!r}"
            )

    if delivery["event"]["type"] in {
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
    }:
        explanation = actual.get("explanation")
        assert isinstance(explanation, str) and len(explanation.strip()) > 0, (
            f"seq={seq} expected non-empty explanation on money event, got {explanation!r}"
        )


async def _run_night0() -> None:
    night0 = json.loads(_find_night0_path().read_text(encoding="utf-8"))
    deliveries = night0["deliveries"]
    smoke_sid = f"S-014-smoke-{uuid.uuid4().hex[:8]}"
    for d in deliveries:
        d["event"]["session_id"] = smoke_sid
    by_seq = {d["event"]["seq"]: d for d in deliveries}

    async with httpx.AsyncClient(base_url=_base_url(), timeout=8.0) as client:
        # seq 1, seq 2 (sequential)
        for d in deliveries:
            if d["wave"] == "seq" and d["event"]["seq"] < 3:
                resp = await client.post("/decide", json=d["event"])
                _assert_delivery_response(d, resp)

        # ooo wave: seq 4 sent first, seq 3 sent 50ms later concurrently
        d4 = by_seq[4]
        d3 = by_seq[3]

        async def _send_delayed(delay_s: float, event: dict) -> httpx.Response:
            if delay_s > 0:
                await asyncio.sleep(delay_s)
            return await client.post("/decide", json=event)

        resp4, resp3 = await asyncio.gather(
            _send_delayed(0.0, d4["event"]),
            _send_delayed(0.05, d3["event"]),
        )
        _assert_delivery_response(d4, resp4)
        _assert_delivery_response(d3, resp3)

        # seq 5, 6, 7 (sequential)
        for d in deliveries:
            if d["wave"] == "seq" and d["event"]["seq"] >= 5:
                resp = await client.post("/decide", json=d["event"])
                _assert_delivery_response(d, resp)


def test_night0_replay() -> None:
    asyncio.run(_run_night0())
