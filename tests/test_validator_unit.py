"""Standalone unit tests for app/validator.py (Problem Statement §7 & §8.4)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from app.validator import ValidationError, validate_event, validate_raw_json

TS_START = "2026-12-10T22:00:00+06:00"
TS_END = "2026-12-11T04:00:00+06:00"
TS_EVENT = "2026-12-10T22:15:00+06:00"
TS_RECV = "2026-12-10T22:15:03+06:00"


def make_customer(**overrides) -> dict:
    cust = {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 1,
        "avg_monthly_out": 25000,
        "home_geo": "Dhaka",
    }
    cust.update(overrides)
    return cust


def make_ruleset(**overrides) -> dict:
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-01",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 50000 Taka or more, then hold it for the analysts as an account takeover, and don't check any further rules.",
            }
        ],
    }
    rs.update(overrides)
    return rs


def make_envelope(event_type: str, seq: int = 2, session_id: str = "S-1", **overrides) -> dict:
    env = {
        "session_id": session_id,
        "seq": seq,
        "type": event_type,
        "ts": TS_EVENT,
        "received_at": TS_RECV,
    }
    env.update(overrides)
    return env


def make_session_start(seq: int = 1, session_id: str = "S-1") -> dict:
    return make_envelope(
        "SESSION_START",
        seq=seq,
        session_id=session_id,
        ts=TS_START,
        received_at=TS_START,
        config={
            "night_start": TS_START,
            "night_end": TS_END,
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
            ],
            "rules": make_ruleset(),
        },
    )


def make_valid_event(event_type: str, **overrides) -> dict:
    if event_type == "SESSION_START":
        ev = make_session_start()
    elif event_type == "SESSION_END":
        ev = make_envelope("SESSION_END", seq=10)
    elif event_type == "RULES_UPDATE":
        ev = make_envelope("RULES_UPDATE", rules=make_ruleset(version="R-2"))
    elif event_type == "ANALYST_VERDICT":
        ev = make_envelope("ANALYST_VERDICT", ref_seq=2, verdict="FRAUD")
    elif event_type == "BENEFICIARY_ADD":
        ev = make_envelope(
            "BENEFICIARY_ADD",
            customer=make_customer(),
            beneficiary={
                "account_id": "X-100",
                "bank": "Pubali Bank",
                "name": "Karim Store",
            },
        )
    elif event_type == "BILL_PAY":
        ev = make_envelope(
            "BILL_PAY",
            customer=make_customer(),
            account_id="A-1",
            amount=1200,
            biller_category="ELECTRICITY",
        )
    elif event_type == "CARD_TXN":
        ev = make_envelope(
            "CARD_TXN",
            customer=make_customer(),
            account_id="A-1",
            amount=3500,
            card_id="CARD-1",
            merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
            entry_mode="POS",
        )
    elif event_type == "DEVICE_CHANGE":
        ev = make_envelope(
            "DEVICE_CHANGE",
            customer=make_customer(),
            old_device_id="D-old",
            new_device_id="D-new",
        )
    elif event_type == "LOGIN":
        ev = make_envelope(
            "LOGIN",
            customer=make_customer(),
            device_id="D-1",
            geo="Dhaka",
            success=True,
        )
    elif event_type == "MFS_CASHOUT":
        ev = make_envelope(
            "MFS_CASHOUT",
            customer=make_customer(),
            account_id="A-1",
            amount=4000,
            agent_id="AG-9",
            geo="Rajshahi",
            memo="cash out",
        )
    elif event_type == "PASSWORD_RESET":
        ev = make_envelope(
            "PASSWORD_RESET",
            customer=make_customer(),
            device_id="D-1",
            method="SMS_OTP",
        )
    elif event_type == "REMITTANCE_IN":
        ev = make_envelope(
            "REMITTANCE_IN",
            customer=make_customer(),
            account_id="A-1",
            amount=25000,
            source_country="MY",
        )
    elif event_type == "SALARY_CREDIT":
        ev = make_envelope(
            "SALARY_CREDIT",
            customer=make_customer(),
            account_id="A-1",
            amount=60000,
            source="Acme Ltd",
        )
    elif event_type == "SIM_SWAP":
        ev = make_envelope("SIM_SWAP", customer=make_customer())
    elif event_type == "TRANSFER":
        ev = make_envelope(
            "TRANSFER",
            customer=make_customer(),
            account_id="A-1",
            amount=15000,
            rail="NPSB",
            device_id="D-1",
            geo="Dhaka",
            counterparty={
                "account_id": "X-771",
                "bank": "Eastern Bank",
                "name": "Rakib Traders",
                "first_seen": None,
            },
            memo="invest bonus",
        )
    else:
        raise ValueError(f"Unsupported test builder type: {event_type}")
    ev.update(overrides)
    return ev


KNOWN_SESSIONS: dict[str, set[str]] = {"S-1": {"A-1", "A-2"}}


def assert_validation_error(fn, expected_code: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        fn()
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == expected_code


# ---------------------------------------------------------------------------
# Valid payloads across all 15 event types & special valid edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "event_type",
    [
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
    ],
)
def test_all_15_event_types_valid(event_type: str) -> None:
    payload = make_valid_event(event_type)
    sessions = copy.deepcopy(KNOWN_SESSIONS)
    snapshot_payload = copy.deepcopy(payload)
    validate_event(payload, sessions)
    assert payload == snapshot_payload
    assert sessions == KNOWN_SESSIONS


def test_night0_events_all_valid() -> None:
    candidates = [
        os.environ.get("NIGHT0_PATH", ""),
        str(Path(__file__).resolve().parents[2] / "problem_set" / "Night_Watch_Night_0.json"),
        str(Path(__file__).resolve().parents[1] / "problem_set" / "Night_Watch_Night_0.json"),
    ]
    night0_file = next((Path(p) for p in candidates if p and Path(p).is_file()), None)
    if night0_file is None:
        pytest.skip("Night_Watch_Night_0.json not found")
    data = json.loads(night0_file.read_text(encoding="utf-8"))
    sessions: dict[str, set[str]] = {}
    for delivery in data["deliveries"]:
        ev = delivery["event"]
        raw = json.dumps(ev).encode("utf-8")
        parsed = validate_raw_json(raw)
        validate_event(parsed, sessions)
        if parsed["type"] == "SESSION_START":
            sessions[parsed["session_id"]] = {
                a["account_id"] for a in parsed["config"]["accounts"]
            }


@pytest.mark.parametrize("memo_val", [None, "", "বেতন বোনাস + bonus"])
def test_optional_memo_valid_variants(memo_val) -> None:
    for etype in ("TRANSFER", "MFS_CASHOUT"):
        ev = make_valid_event(etype)
        ev["memo"] = memo_val
        validate_event(ev, KNOWN_SESSIONS)
        ev_absent = make_valid_event(etype)
        ev_absent.pop("memo", None)
        validate_event(ev_absent, KNOWN_SESSIONS)


def test_counterparty_first_seen_date_and_null() -> None:
    ev_null = make_valid_event("TRANSFER")
    ev_null["counterparty"]["first_seen"] = None
    validate_event(ev_null, KNOWN_SESSIONS)

    ev_date = make_valid_event("TRANSFER")
    ev_date["counterparty"]["first_seen"] = "2026-01-15"
    validate_event(ev_date, KNOWN_SESSIONS)


def test_extra_unknown_fields_ignored() -> None:
    ev = make_valid_event("TRANSFER", unknown_top={"x": 1}, trace_id="t-99")
    ev["customer"]["vip_tier"] = "GOLD"
    ev["counterparty"]["risk_hint"] = 42
    validate_event(ev, KNOWN_SESSIONS)

    ss = make_valid_event("SESSION_START", extra_envelope=True)
    ss["config"]["extra_cfg"] = "ignored"
    ss["config"]["accounts"][0]["branch"] = "Motijheel"
    ss["config"]["rules"]["extra_meta"] = 123
    ss["config"]["rules"]["default"]["extra_def"] = "ok"
    validate_event(ss, KNOWN_SESSIONS)


def test_zero_boundaries_and_large_amounts() -> None:
    ss = make_valid_event("SESSION_START")
    ss["config"]["hold_capacity_per_hour"] = 0
    ss["config"]["accounts"][0]["balance"] = 0
    validate_event(ss, KNOWN_SESSIONS)

    ev = make_valid_event("TRANSFER", amount=10_000_000_000)
    ev["customer"]["account_age_days"] = 0
    ev["customer"]["last_active_days"] = 0
    ev["customer"]["avg_monthly_out"] = 0
    validate_event(ev, KNOWN_SESSIONS)


def test_all_enums_valid() -> None:
    for seg in ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"):
        ev = make_valid_event("SIM_SWAP", customer=make_customer(segment=seg))
        validate_event(ev, KNOWN_SESSIONS)
    for band in ("18-25", "26-35", "36-45", "46-59", "60+"):
        ev = make_valid_event("SIM_SWAP", customer=make_customer(age_band=band))
        validate_event(ev, KNOWN_SESSIONS)
    for rail in ("NPSB", "BEFTN", "RTGS"):
        ev = make_valid_event("TRANSFER", rail=rail)
        validate_event(ev, KNOWN_SESSIONS)
    internal = make_valid_event("TRANSFER", rail="INTERNAL")
    internal["counterparty"]["account_id"] = "A-2"
    validate_event(internal, KNOWN_SESSIONS)
    for mode in ("ONLINE", "POS"):
        ev = make_valid_event("CARD_TXN", entry_mode=mode)
        validate_event(ev, KNOWN_SESSIONS)
    for verdict in ("FRAUD", "LEGIT"):
        ev = make_valid_event("ANALYST_VERDICT", verdict=verdict)
        validate_event(ev, KNOWN_SESSIONS)


# ---------------------------------------------------------------------------
# MALFORMED_JSON
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{bad",
        b"\xff\xfe",
        b"[]",
        b'"hi"',
        b"null",
        b"123",
        b"true",
        b'{"amount": NaN}',
        b'{"amount": Infinity}',
        b'{"amount": -Infinity}',
    ],
)
def test_malformed_json(raw: bytes) -> None:
    assert_validation_error(lambda: validate_raw_json(raw), "MALFORMED_JSON")


# ---------------------------------------------------------------------------
# MISSING_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["session_id", "seq", "type", "ts", "received_at"])
def test_missing_and_null_envelope_fields(key: str) -> None:
    ev_missing = make_valid_event("SESSION_END")
    del ev_missing[key]
    assert_validation_error(lambda: validate_event(ev_missing, KNOWN_SESSIONS), "MISSING_FIELD")

    ev_null = make_valid_event("SESSION_END")
    ev_null[key] = None
    assert_validation_error(lambda: validate_event(ev_null, KNOWN_SESSIONS), "MISSING_FIELD")


def test_missing_counterparty_first_seen_key() -> None:
    ev = make_valid_event("TRANSFER")
    del ev["counterparty"]["first_seen"]
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "MISSING_FIELD")


@pytest.mark.parametrize(
    "cust_key",
    ["id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo"],
)
def test_missing_and_null_customer_fields(cust_key: str) -> None:
    ev = make_valid_event("SIM_SWAP")
    del ev["customer"][cust_key]
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "MISSING_FIELD")

    ev2 = make_valid_event("SIM_SWAP")
    ev2["customer"][cust_key] = None
    assert_validation_error(lambda: validate_event(ev2, KNOWN_SESSIONS), "MISSING_FIELD")


@pytest.mark.parametrize(
    "event_type,field",
    [
        ("SESSION_START", "config"),
        ("RULES_UPDATE", "rules"),
        ("ANALYST_VERDICT", "ref_seq"),
        ("ANALYST_VERDICT", "verdict"),
        ("BENEFICIARY_ADD", "beneficiary"),
        ("BILL_PAY", "biller_category"),
        ("CARD_TXN", "merchant"),
        ("CARD_TXN", "entry_mode"),
        ("DEVICE_CHANGE", "old_device_id"),
        ("DEVICE_CHANGE", "new_device_id"),
        ("LOGIN", "success"),
        ("MFS_CASHOUT", "agent_id"),
        ("PASSWORD_RESET", "method"),
        ("REMITTANCE_IN", "source_country"),
        ("SALARY_CREDIT", "source"),
        ("SIM_SWAP", "customer"),
        ("TRANSFER", "rail"),
        ("TRANSFER", "counterparty"),
    ],
)
def test_missing_event_specific_fields(event_type: str, field: str) -> None:
    ev = make_valid_event(event_type)
    del ev[field]
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "MISSING_FIELD")

    ev_null = make_valid_event(event_type)
    ev_null[field] = None
    assert_validation_error(lambda: validate_event(ev_null, KNOWN_SESSIONS), "MISSING_FIELD")


def test_missing_nested_config_merchant_beneficiary_counterparty() -> None:
    ss = make_valid_event("SESSION_START")
    del ss["config"]["gap_timeout_ms"]
    assert_validation_error(lambda: validate_event(ss, KNOWN_SESSIONS), "MISSING_FIELD")

    ss2 = make_valid_event("SESSION_START")
    del ss2["config"]["accounts"][0]["balance"]
    assert_validation_error(lambda: validate_event(ss2, KNOWN_SESSIONS), "MISSING_FIELD")

    ss3 = make_valid_event("SESSION_START")
    del ss3["config"]["rules"]["default"]["decision"]
    assert_validation_error(lambda: validate_event(ss3, KNOWN_SESSIONS), "MISSING_FIELD")

    card = make_valid_event("CARD_TXN")
    del card["merchant"]["country"]
    assert_validation_error(lambda: validate_event(card, KNOWN_SESSIONS), "MISSING_FIELD")

    ben = make_valid_event("BENEFICIARY_ADD")
    del ben["beneficiary"]["bank"]
    assert_validation_error(lambda: validate_event(ben, KNOWN_SESSIONS), "MISSING_FIELD")

    tr = make_valid_event("TRANSFER")
    del tr["counterparty"]["name"]
    assert_validation_error(lambda: validate_event(tr, KNOWN_SESSIONS), "MISSING_FIELD")


# ---------------------------------------------------------------------------
# INVALID_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_amount", [0, -5, 10.5, True, False, "100"])
def test_invalid_amount_values(bad_amount) -> None:
    for etype in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"):
        ev = make_valid_event(etype, amount=bad_amount)
        assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "INVALID_FIELD")


@pytest.mark.parametrize("bad_seq", [0, -1, 1.5, True, False, "2"])
def test_invalid_seq_values(bad_seq) -> None:
    ev = make_valid_event("SESSION_END", seq=bad_seq)
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "INVALID_FIELD")


@pytest.mark.parametrize("bad_type", [123, True, False, [], {}])
def test_invalid_non_string_type(bad_type) -> None:
    ev = make_valid_event("SESSION_END", type=bad_type)
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "INVALID_FIELD")


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-12-10T22:15:00Z",
        "2026-12-10T22:15:00+00:00",
        "2026-12-10T22:15:00-06:00",
        "2026-12-10T22:15:00.123+06:00",
        "2026-02-30T10:00:00+06:00",
        "2026-12-10T25:00:00+06:00",
        "2026-12-10t22:15:00+06:00",
        "2026-12-10 22:15:00+06:00",
        "2026-12-10T22:15:00+06:00\n",
        123456,
    ],
)
def test_invalid_timestamps(bad_ts) -> None:
    ev = make_valid_event("SESSION_END", ts=bad_ts)
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "INVALID_FIELD")

    ev2 = make_valid_event("SESSION_END", received_at=bad_ts)
    assert_validation_error(lambda: validate_event(ev2, KNOWN_SESSIONS), "INVALID_FIELD")


@pytest.mark.parametrize(
    "bad_date",
    [
        "2026-02-30",
        "2026/01/15",
        "2026-01-15T00:00:00+06:00",
        "2026-01-15\n",
        "",
        123,
    ],
)
def test_invalid_first_seen_dates(bad_date) -> None:
    ev = make_valid_event("TRANSFER")
    ev["counterparty"]["first_seen"] = bad_date
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "INVALID_FIELD")


def test_invalid_enums_and_booleans_and_types() -> None:
    assert_validation_error(
        lambda: validate_event(make_valid_event("TRANSFER", rail="SWIFT"), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(make_valid_event("TRANSFER", rail=["NPSB"]), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(
            make_valid_event("SIM_SWAP", customer=make_customer(segment="VIP")),
            KNOWN_SESSIONS,
        ),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(
            make_valid_event("SIM_SWAP", customer=make_customer(age_band="65+")),
            KNOWN_SESSIONS,
        ),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(
            make_valid_event("SIM_SWAP", customer=make_customer(account_age_days=True)),
            KNOWN_SESSIONS,
        ),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(
            make_valid_event("SIM_SWAP", customer=make_customer(avg_monthly_out=-1)),
            KNOWN_SESSIONS,
        ),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(make_valid_event("CARD_TXN", entry_mode="ATM"), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(make_valid_event("ANALYST_VERDICT", verdict="OK"), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(make_valid_event("ANALYST_VERDICT", ref_seq=True), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    for bad_success in ("true", 1, 0):
        assert_validation_error(
            lambda: validate_event(make_valid_event("LOGIN", success=bad_success), KNOWN_SESSIONS),
            "INVALID_FIELD",
        )
    assert_validation_error(
        lambda: validate_event(make_valid_event("TRANSFER", memo=123), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )
    assert_validation_error(
        lambda: validate_event(make_valid_event("SESSION_END", session_id=""), KNOWN_SESSIONS),
        "INVALID_FIELD",
    )


# ---------------------------------------------------------------------------
# UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("unknown_type", ["WIRE_TRANSFER", "", "transfer"])
def test_unknown_type(unknown_type: str) -> None:
    ev = make_valid_event("SESSION_END", type=unknown_type)
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "UNKNOWN_TYPE")


def test_unknown_session() -> None:
    ev = make_valid_event("SESSION_END", session_id="S-DOES-NOT-EXIST")
    assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "UNKNOWN_SESSION")


def test_unknown_account() -> None:
    for etype in ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"):
        ev = make_valid_event(etype, account_id="A-999")
        assert_validation_error(lambda: validate_event(ev, KNOWN_SESSIONS), "UNKNOWN_ACCOUNT")

    # INTERNAL transfer with unknown counterparty.account_id -> UNKNOWN_ACCOUNT
    internal_bad = make_valid_event("TRANSFER", rail="INTERNAL")
    internal_bad["counterparty"]["account_id"] = "X-999"
    assert_validation_error(lambda: validate_event(internal_bad, KNOWN_SESSIONS), "UNKNOWN_ACCOUNT")

    # External X-999 IS allowed on NPSB
    external_ok = make_valid_event("TRANSFER", rail="NPSB")
    external_ok["counterparty"]["account_id"] = "X-999"
    validate_event(external_ok, KNOWN_SESSIONS)
