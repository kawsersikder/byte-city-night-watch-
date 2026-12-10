"""Per-session isolation, async concurrency control, OOO seq reorder buffer, and idempotency."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.compiler import CompilationFailedError, RuleCompiler
from app.features import ALL_EVENT_TYPES, MONEY_EVENT_TYPES, VALID_REASON_CODES
from app.ledger import BankLedger
from app.validator import ValidationError, validate_event, validate_raw_json

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
_RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
_ENTRY_MODES = frozenset({"ONLINE", "POS"})
_VERDICTS = frozenset({"FRAUD", "LEGIT"})
_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})


def _is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {val}")


def _strict_parse_raw_json(raw_bytes: bytes) -> dict[str, Any]:
    try:
        text = raw_bytes.decode("utf-8")
        data = json.loads(text, parse_constant=_reject_json_constant)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return data


def _parse_valid_ts(v: Any) -> datetime | None:
    if not isinstance(v, str) or not _TS_RE.match(v):
        return None
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def _is_valid_date(v: Any) -> bool:
    if not isinstance(v, str) or not _DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


def _req(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _in_set(v: Any, allowed: frozenset[str]) -> bool:
    return isinstance(v, str) and v in allowed


def _validate_ruleset_obj(rules_obj: Any) -> None:
    if not isinstance(rules_obj, dict):
        raise ValidationError(400, "INVALID_FIELD")
    ver = _req(rules_obj, "version")
    dflt = _req(rules_obj, "default")
    rlist = _req(rules_obj, "rules")
    if not isinstance(ver, str) or not isinstance(dflt, dict) or not isinstance(rlist, list):
        raise ValidationError(400, "INVALID_FIELD")
    d_dec = _req(dflt, "decision")
    d_rsn = _req(dflt, "reason")
    if not _in_set(d_dec, _DECISIONS) or not _in_set(d_rsn, VALID_REASON_CODES):
        raise ValidationError(400, "INVALID_FIELD")
    for r in rlist:
        if not isinstance(r, dict):
            raise ValidationError(400, "INVALID_FIELD")
        rid = _req(r, "id")
        prio = _req(r, "priority")
        ena = _req(r, "enabled")
        txt = _req(r, "text")
        if (
            not isinstance(rid, str)
            or not rid
            or not _is_strict_int(prio)
            or not isinstance(ena, bool)
            or not isinstance(txt, str)
        ):
            raise ValidationError(400, "INVALID_FIELD")


def _validate_customer(cust: Any) -> None:
    if not isinstance(cust, dict):
        raise ValidationError(400, "INVALID_FIELD")
    cid = _req(cust, "id")
    seg = _req(cust, "segment")
    age = _req(cust, "age_band")
    aage = _req(cust, "account_age_days")
    lact = _req(cust, "last_active_days")
    avg = _req(cust, "avg_monthly_out")
    hgeo = _req(cust, "home_geo")
    if (
        not isinstance(cid, str)
        or not cid
        or not _in_set(seg, _SEGMENTS)
        or not _in_set(age, _AGE_BANDS)
        or not _is_strict_int(aage)
        or aage < 0
        or not _is_strict_int(lact)
        or lact < 0
        or not _is_strict_int(avg)
        or avg < 0
        or not isinstance(hgeo, str)
    ):
        raise ValidationError(400, "INVALID_FIELD")


def _fallback_validate_event(payload: dict[str, Any], known_sessions: dict[str, set[str]]) -> None:
    """Strict schema validator used until app.validator.validate_event is merged."""
    sid = _req(payload, "session_id")
    seq = _req(payload, "seq")
    ev_type = _req(payload, "type")
    ts = _req(payload, "ts")
    rec_at = _req(payload, "received_at")

    if not isinstance(ev_type, str) or ev_type not in ALL_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")
    if not isinstance(sid, str) or not sid or not _is_strict_int(seq) or seq <= 0:
        raise ValidationError(400, "INVALID_FIELD")

    ts_dt = _parse_valid_ts(ts)
    rec_dt = _parse_valid_ts(rec_at)
    if ts_dt is None or rec_dt is None or rec_dt < ts_dt:
        raise ValidationError(400, "INVALID_FIELD")

    if ev_type != "SESSION_START" and sid not in known_sessions:
        raise ValidationError(400, "UNKNOWN_SESSION")

    if ev_type == "SESSION_START":
        if seq != 1:
            raise ValidationError(400, "INVALID_FIELD")
        cfg = _req(payload, "config")
        if not isinstance(cfg, dict):
            raise ValidationError(400, "INVALID_FIELD")
        ns = _req(cfg, "night_start")
        ne = _req(cfg, "night_end")
        cap = _req(cfg, "hold_capacity_per_hour")
        gap = _req(cfg, "gap_timeout_ms")
        accts = _req(cfg, "accounts")
        rules = _req(cfg, "rules")
        if (
            _parse_valid_ts(ns) is None
            or _parse_valid_ts(ne) is None
            or not _is_strict_int(cap)
            or cap < 0
            or not _is_strict_int(gap)
            or gap <= 0
            or not isinstance(accts, list)
            or len(accts) == 0
        ):
            raise ValidationError(400, "INVALID_FIELD")
        seen_accts: set[str] = set()
        seen_custs: set[str] = set()
        for a in accts:
            if not isinstance(a, dict):
                raise ValidationError(400, "INVALID_FIELD")
            aid = _req(a, "account_id")
            cid = _req(a, "customer_id")
            bal = _req(a, "balance")
            if (
                not isinstance(aid, str)
                or not aid
                or aid in seen_accts
                or not isinstance(cid, str)
                or not cid
                or cid in seen_custs
                or not _is_strict_int(bal)
                or bal < 0
            ):
                raise ValidationError(400, "INVALID_FIELD")
            seen_accts.add(aid)
            seen_custs.add(cid)
        _validate_ruleset_obj(rules)
        return

    if ev_type == "SESSION_END":
        return

    if ev_type == "RULES_UPDATE":
        _validate_ruleset_obj(_req(payload, "rules"))
        return

    if ev_type == "ANALYST_VERDICT":
        ref_seq = _req(payload, "ref_seq")
        verdict = _req(payload, "verdict")
        if not _is_strict_int(ref_seq) or ref_seq <= 0 or not _in_set(verdict, _VERDICTS):
            raise ValidationError(400, "INVALID_FIELD")
        return

    _validate_customer(_req(payload, "customer"))

    if ev_type == "SIM_SWAP":
        return
    if ev_type == "DEVICE_CHANGE":
        old_d = _req(payload, "old_device_id")
        new_d = _req(payload, "new_device_id")
        if not isinstance(old_d, str) or not old_d or not isinstance(new_d, str) or not new_d:
            raise ValidationError(400, "INVALID_FIELD")
        return
    if ev_type == "LOGIN":
        did = _req(payload, "device_id")
        geo = _req(payload, "geo")
        suc = _req(payload, "success")
        if not isinstance(did, str) or not did or not isinstance(geo, str) or not isinstance(suc, bool):
            raise ValidationError(400, "INVALID_FIELD")
        return
    if ev_type == "PASSWORD_RESET":
        did = _req(payload, "device_id")
        method = _req(payload, "method")
        if not isinstance(did, str) or not did or not isinstance(method, str):
            raise ValidationError(400, "INVALID_FIELD")
        return
    if ev_type == "BENEFICIARY_ADD":
        ben = _req(payload, "beneficiary")
        if not isinstance(ben, dict):
            raise ValidationError(400, "INVALID_FIELD")
        baid = _req(ben, "account_id")
        bbank = _req(ben, "bank")
        bname = _req(ben, "name")
        if not isinstance(baid, str) or not baid or not isinstance(bbank, str) or not isinstance(bname, str):
            raise ValidationError(400, "INVALID_FIELD")
        return

    # Money events
    acct = _req(payload, "account_id")
    amt = _req(payload, "amount")
    if not isinstance(acct, str) or not acct or not _is_strict_int(amt) or amt <= 0:
        raise ValidationError(400, "INVALID_FIELD")

    if ev_type == "BILL_PAY":
        bc = _req(payload, "biller_category")
        if not isinstance(bc, str):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "SALARY_CREDIT":
        src = _req(payload, "source")
        if not isinstance(src, str):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "REMITTANCE_IN":
        sc = _req(payload, "source_country")
        if not isinstance(sc, str):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "CARD_TXN":
        cid = _req(payload, "card_id")
        em = _req(payload, "entry_mode")
        merch = _req(payload, "merchant")
        if not isinstance(cid, str) or not cid or not _in_set(em, _ENTRY_MODES) or not isinstance(merch, dict):
            raise ValidationError(400, "INVALID_FIELD")
        mid = _req(merch, "id")
        mcat = _req(merch, "category")
        mcty = _req(merch, "country")
        if not isinstance(mid, str) or not mid or not isinstance(mcat, str) or not isinstance(mcty, str):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "MFS_CASHOUT":
        aid = _req(payload, "agent_id")
        geo = _req(payload, "geo")
        if not isinstance(aid, str) or not aid or not isinstance(geo, str):
            raise ValidationError(400, "INVALID_FIELD")
        memo = payload.get("memo")
        if memo is not None and not isinstance(memo, str):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "TRANSFER":
        rail = _req(payload, "rail")
        did = _req(payload, "device_id")
        geo = _req(payload, "geo")
        cp = _req(payload, "counterparty")
        if not _in_set(rail, _RAILS) or not isinstance(did, str) or not did or not isinstance(geo, str) or not isinstance(cp, dict):
            raise ValidationError(400, "INVALID_FIELD")
        caid = _req(cp, "account_id")
        cbank = _req(cp, "bank")
        cname = _req(cp, "name")
        if not isinstance(caid, str) or not caid or not isinstance(cbank, str) or not isinstance(cname, str):
            raise ValidationError(400, "INVALID_FIELD")
        if "first_seen" not in cp:
            raise ValidationError(400, "MISSING_FIELD")
        if cp["first_seen"] is not None and not _is_valid_date(cp["first_seen"]):
            raise ValidationError(400, "INVALID_FIELD")
        memo = payload.get("memo")
        if memo is not None and not isinstance(memo, str):
            raise ValidationError(400, "INVALID_FIELD")

    if ev_type in MONEY_EVENT_TYPES:
        valid_accts = known_sessions[sid]
        if acct not in valid_accts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if ev_type == "TRANSFER" and payload["rail"] == "INTERNAL":
            if payload["counterparty"]["account_id"] not in valid_accts:
                raise ValidationError(400, "UNKNOWN_ACCOUNT")


def _canonical_json(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "received_at"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class StoredResponse:
    canonical: str
    status: int
    body: dict[str, Any]


@dataclass
class PendingEvent:
    canonical: str
    payload: dict[str, Any]
    futures: list[asyncio.Future[tuple[int, dict[str, Any]]]] = field(default_factory=list)
    precompile_task: asyncio.Task[dict[str, Any]] | None = None


class SessionState:
    """Isolated runtime state for a single simulated night (session_id)."""

    def __init__(
        self,
        session_id: str,
        gap_timeout_ms: int,
        ledger: BankLedger,
        compiled_ruleset: dict[str, Any],
    ) -> None:
        self.session_id = session_id
        self.gap_timeout_s = gap_timeout_ms / 1000.0
        self.ledger = ledger
        self.compiled_ruleset = compiled_ruleset
        self.lock = asyncio.Lock()
        self.next_seq: int = 1
        self.processed: dict[int, StoredResponse] = {}
        self.pending: dict[int, PendingEvent] = {}
        self.missing_deadlines: dict[int, float] = {}
        self.gap_timer_task: asyncio.Task[None] | None = None
        self.gap_target_deadline: float | None = None
        self.ended_at: float | None = None
        self.history_trimmed: bool = False


class SessionManager:
    """Routes incoming /decide events across isolated sessions with OOO & concurrency safety."""

    def __init__(self, compiler: RuleCompiler | None = None) -> None:
        self._compiler = compiler or RuleCompiler()
        self._sessions: dict[str, SessionState] = {}
        self._known_sessions: dict[str, set[str]] = {}
        self._inflight_starts: dict[str, asyncio.Future[tuple[int, dict[str, Any]]]] = {}
        self._init_lock = asyncio.Lock()

    def _validate(self, payload: dict[str, Any]) -> None:
        _fallback_validate_event(payload, self._known_sessions)

    async def handle_raw_request(self, raw_bytes: bytes) -> tuple[int, dict[str, Any]]:
        """Validate, reorder, execute, and return (http_status, json_body)."""
        try:
            payload = _strict_parse_raw_json(raw_bytes)
            self._validate(payload)
        except ValidationError as exc:
            return exc.status_code, {"error": exc.code}

        session_id: str = payload["session_id"]
        seq: int = payload["seq"]
        ev_type: str = payload["type"]
        canonical = _canonical_json(payload)

        if ev_type == "SESSION_START":
            return await self._handle_session_start(session_id, seq, payload, canonical)

        session = self._sessions.get(session_id)
        if session is None:
            return 400, {"error": "UNKNOWN_SESSION"}

        loop = asyncio.get_running_loop()
        wait_future: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with session.lock:
            # 1. Idempotency check on already-processed events
            if seq in session.processed:
                stored = session.processed[seq]
                if stored.canonical == canonical:
                    return stored.status, stored.body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Idempotency / mismatch check on buffered pending events
            if seq in session.pending:
                pend = session.pending[seq]
                if pend.canonical != canonical:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                wait_future = loop.create_future()
                pend.futures.append(wait_future)
            elif seq < session.next_seq:
                # 3. Dropped / skipped sequence arriving too late
                return 409, {"error": "STALE_SEQ"}
            elif seq == session.next_seq:
                # 4. In-order event: if RULES_UPDATE, compile outside session.lock via precompile task!
                session.missing_deadlines.pop(seq, None)
                if ev_type == "RULES_UPDATE":
                    self._cancel_gap_timer(session)
                    wait_future = loop.create_future()
                    pre_task = asyncio.create_task(self._compiler.compile_ruleset(payload["rules"]))
                    session.pending[seq] = PendingEvent(
                        canonical=canonical,
                        payload=payload,
                        futures=[wait_future],
                        precompile_task=pre_task,
                    )
                    asyncio.create_task(self._drain_background(session))
                else:
                    status, body = await self._execute_locked(session, seq, payload, canonical)
                    next_pend = session.pending.get(session.next_seq)
                    if (
                        next_pend is not None
                        and next_pend.precompile_task is not None
                        and not next_pend.precompile_task.done()
                    ):
                        self._cancel_gap_timer(session)
                        asyncio.create_task(self._drain_background(session))
                    else:
                        await self._drain_consecutive_locked(session)
                        self._ensure_gap_timer_locked(session)
                    return status, body
            else:
                # 5. Out-of-order future event: anchor deadlines for missing seqs on earliest arrival
                now = time.monotonic()
                for m in range(session.next_seq, seq):
                    if m not in session.processed and m not in session.pending and m not in session.missing_deadlines:
                        session.missing_deadlines[m] = now + session.gap_timeout_s
                session.missing_deadlines.pop(seq, None)

                wait_future = loop.create_future()
                pre_task: asyncio.Task[dict[str, Any]] | None = None
                if ev_type == "RULES_UPDATE":
                    pre_task = asyncio.create_task(self._compiler.compile_ruleset(payload["rules"]))
                session.pending[seq] = PendingEvent(
                    canonical=canonical,
                    payload=payload,
                    futures=[wait_future],
                    precompile_task=pre_task,
                )
                self._ensure_gap_timer_locked(session)

        assert wait_future is not None
        return await asyncio.wait_for(wait_future, timeout=7.8)

    async def _handle_session_start(
        self,
        session_id: str,
        seq: int,
        payload: dict[str, Any],
        canonical: str,
    ) -> tuple[int, dict[str, Any]]:
        loop = asyncio.get_running_loop()
        existing_session: SessionState | None = None
        inflight_wait: asyncio.Future[tuple[int, dict[str, Any]]] | None = None
        my_start_fut: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with self._init_lock:
            existing = self._sessions.get(session_id)
            if existing is not None:
                existing_session = existing
            elif session_id in self._inflight_starts:
                inflight_wait = self._inflight_starts[session_id]
            else:
                if seq != 1:
                    return 400, {"error": "INVALID_FIELD"}
                my_start_fut = loop.create_future()
                self._inflight_starts[session_id] = my_start_fut

        if existing_session is not None:
            async with existing_session.lock:
                if seq in existing_session.processed:
                    stored = existing_session.processed[seq]
                    if stored.canonical == canonical:
                        return stored.status, stored.body
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                return 409, {"error": "STALE_SEQ"}

        if inflight_wait is not None:
            await inflight_wait
            existing = self._sessions.get(session_id)
            if existing is not None:
                async with existing.lock:
                    if seq in existing.processed:
                        stored = existing.processed[seq]
                        if stored.canonical == canonical:
                            return stored.status, stored.body
                        return 409, {"error": "PAYLOAD_MISMATCH"}
                    return 409, {"error": "STALE_SEQ"}
            return 500, {"error": "SESSION_INIT_FAILED"}

        assert my_start_fut is not None
        cfg = payload["config"]
        accounts = cfg["accounts"]
        acct_ids = {a["account_id"] for a in accounts}
        ledger = BankLedger(accounts, cfg["hold_capacity_per_hour"])
        raw_rules = cfg["rules"]

        succeeded = False
        try:
            # Compile OUTSIDE _init_lock so concurrent SESSION_STARTs run in parallel!
            try:
                compiled = await self._compiler.compile_ruleset(raw_rules)
                status = 200
                body = ledger.process_event(payload, compiled)
            except CompilationFailedError:
                dflt = raw_rules.get("default") if isinstance(raw_rules.get("default"), dict) else {}
                compiled = {
                    "version": raw_rules.get("version", ""),
                    "default": {
                        "decision": dflt.get("decision", "APPROVE"),
                        "reason": dflt.get("reason", "NONE"),
                    },
                    "rules": [],
                }
                status = 422
                body = {"error": "COMPILATION_FAILED"}

            session = SessionState(
                session_id=session_id,
                gap_timeout_ms=int(cfg["gap_timeout_ms"]),
                ledger=ledger,
                compiled_ruleset=compiled,
            )
            session.processed[1] = StoredResponse(canonical=canonical, status=status, body=body)
            session.next_seq = 2

            async with self._init_lock:
                self._sessions[session_id] = session
                self._known_sessions[session_id] = acct_ids
                self._inflight_starts.pop(session_id, None)
                self._trim_old_ended_sessions_locked()
            succeeded = True
            if not my_start_fut.done():
                my_start_fut.set_result((status, body))
            return status, body
        finally:
            if not succeeded:
                self._inflight_starts.pop(session_id, None)
                if not my_start_fut.done():
                    my_start_fut.set_result((500, {"error": "SESSION_INIT_FAILED"}))

    async def _execute_locked(
        self,
        session: SessionState,
        seq: int,
        payload: dict[str, Any],
        canonical: str,
        precompile_task: asyncio.Task[dict[str, Any]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        ev_type = payload["type"]
        try:
            if ev_type == "RULES_UPDATE":
                raw_rules = payload["rules"]
                try:
                    if precompile_task is not None:
                        new_compiled = await precompile_task
                    else:
                        new_compiled = await self._compiler.compile_ruleset(raw_rules)
                    session.compiled_ruleset = new_compiled
                    status = 200
                    body = session.ledger.process_event(payload, session.compiled_ruleset)
                except CompilationFailedError:
                    status = 422
                    body = {"error": "COMPILATION_FAILED"}
            else:
                status = 200
                body = session.ledger.process_event(payload, session.compiled_ruleset)
                if ev_type == "SESSION_END" and session.ended_at is None:
                    session.ended_at = time.monotonic()
        except Exception as exc:
            status = 500
            body = {"error": f"INTERNAL_ERROR: {exc}"}

        session.processed[seq] = StoredResponse(canonical=canonical, status=status, body=body)
        session.next_seq = seq + 1
        session.missing_deadlines.pop(seq, None)
        return status, body

    async def _drain_consecutive_locked(self, session: SessionState) -> None:
        while session.next_seq in session.pending:
            seq = session.next_seq
            pend = session.pending.pop(seq)
            try:
                status, body = await self._execute_locked(
                    session, seq, pend.payload, pend.canonical, precompile_task=pend.precompile_task
                )
            except Exception as exc:
                status, body = 500, {"error": f"INTERNAL_ERROR: {exc}"}
                session.processed[seq] = StoredResponse(canonical=pend.canonical, status=status, body=body)
                session.next_seq = seq + 1
            finally:
                for fut in pend.futures:
                    if not fut.done():
                        fut.set_result((status, body))

    async def _drain_background(self, session: SessionState) -> None:
        while True:
            pending_compile: asyncio.Task[dict[str, Any]] | None = None
            async with session.lock:
                pend = session.pending.get(session.next_seq)
                if pend is None:
                    self._ensure_gap_timer_locked(session)
                    return
                if pend.precompile_task is not None and not pend.precompile_task.done():
                    pending_compile = pend.precompile_task
                else:
                    try:
                        await self._drain_consecutive_locked(session)
                    finally:
                        self._ensure_gap_timer_locked(session)
                    # Check if next pending item is an uncompleted precompile task
                    nxt = session.pending.get(session.next_seq)
                    if nxt is None or nxt.precompile_task is None or nxt.precompile_task.done():
                        return
                    pending_compile = nxt.precompile_task

            if pending_compile is not None:
                try:
                    await pending_compile
                except Exception:
                    pass

    def _cancel_gap_timer(self, session: SessionState) -> None:
        if session.gap_timer_task is not None:
            session.gap_timer_task.cancel()
            session.gap_timer_task = None
            session.gap_target_deadline = None

    def _ensure_gap_timer_locked(self, session: SessionState) -> None:
        if not session.pending:
            self._cancel_gap_timer(session)
            return

        min_pend = min(session.pending.keys())
        now = time.monotonic()
        earliest: float | None = None
        for m in range(session.next_seq, min_pend):
            if m in session.processed or m in session.pending:
                continue
            dl = session.missing_deadlines.setdefault(m, now + session.gap_timeout_s)
            if earliest is None or dl < earliest:
                earliest = dl

        if earliest is None:
            return

        if (
            session.gap_timer_task is not None
            and not session.gap_timer_task.done()
            and session.gap_target_deadline is not None
            and abs(session.gap_target_deadline - earliest) < 1e-4
        ):
            return

        self._cancel_gap_timer(session)
        session.gap_target_deadline = earliest
        delay = max(0.0, earliest - now)
        session.gap_timer_task = asyncio.create_task(self._gap_timeout_handler(session, delay))

    async def _gap_timeout_handler(self, session: SessionState, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return

        try:
            async with session.lock:
                session.gap_timer_task = None
                session.gap_target_deadline = None
                try:
                    if not session.pending:
                        return
                    now = time.monotonic()
                    min_pend = min(session.pending.keys())
                    # Skip all missing slots whose deadline has arrived
                    while session.next_seq < min_pend:
                        m = session.next_seq
                        if m in session.processed or m in session.pending:
                            break
                        dl = session.missing_deadlines.get(m, now)
                        if dl <= now + 1e-4:
                            session.missing_deadlines.pop(m, None)
                            session.next_seq += 1
                        else:
                            break
                    await self._drain_consecutive_locked(session)
                finally:
                    self._ensure_gap_timer_locked(session)
        except Exception:
            pass

    def _trim_old_ended_sessions_locked(self) -> None:
        now = time.monotonic()
        for s in self._sessions.values():
            if not s.history_trimmed and s.ended_at is not None and (now - s.ended_at) > 900.0:
                s.ledger.history.clear()
                s.history_trimmed = True
